"""Step 2 - Backend: disponibilità degli spazi e prenotazioni singole.

Scelte da saper motivare all'orale:
- Flask + sqlite3 senza ORM: le query SQL sono esplicite e spiegabili.
- Le regole di business stanno in costanti in cima al file: un solo punto da cambiare.
- Le regole che coinvolgono più righe (capienza, limite giornaliero, sovrapposizioni
  dello stesso utente) si controllano DENTRO una transazione BEGIN IMMEDIATE,
  così due richieste simultanee non possono superarle entrambe (race condition).
- L'identità dell'utente è provvisoria (header X-Utente-Id): verrà sostituita dal
  login OAuth2 in uno step successivo.
"""
import csv
import io
import os
import queue
import re
import secrets
import sqlite3
import threading
from datetime import datetime, timedelta

from flask import Flask, Response, g, jsonify, redirect, request, send_from_directory, session, url_for

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("TESINA_DB", os.path.join(BASE_DIR, "tesina.db"))
SCHEMA_PATHS = [
    os.path.join(BASE_DIR, "db", "schema_v2.sql"),
    os.path.join(BASE_DIR, "schema_v2.sql"),
]

# ------------------------------------------------------------ regole di business
MAX_ORE_SINGOLO = 3          # durata massima di una prenotazione singola
MAX_PRENOTAZIONI_GIORNO = 2  # prenotazioni al giorno per utente (le annullate non contano)

app = Flask(__name__)

# ------------------------------------------------------------ configurazione login
# I segreti arrivano da variabili d'ambiente: MAI scritti nel codice (il repository è pubblico).
app.secret_key = os.environ.get("SECRET_KEY", "solo-sviluppo-cambiami")
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")
GOOGLE_ID = os.environ.get("GOOGLE_CLIENT_ID")
GOOGLE_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET")
DOMINIO = os.environ.get("DOMINIO_UNIVERSITARIO", "").lower()   # es. studenti.universita.it
LOGIN_GOOGLE = bool(GOOGLE_ID and GOOGLE_SECRET and DOMINIO)
# Il login di prova resta attivo solo se Google non è configurato (o se richiesto: LOGIN_PROVA=1)
LOGIN_PROVA = os.environ.get("LOGIN_PROVA", "0" if LOGIN_GOOGLE else "1") == "1"


@app.get("/")
def home():
    """Serve la pagina principale del frontend (cartella static)."""
    return send_from_directory(os.path.join(BASE_DIR, "static"), "index.html")


class RegolaViolata(Exception):
    """Una regola di business non è rispettata: diventa una risposta JSON di errore."""

    def __init__(self, messaggio, codice=409):
        super().__init__(messaggio)
        self.messaggio = messaggio
        self.codice = codice


@app.errorhandler(RegolaViolata)
def gestisci_regola_violata(e):
    return jsonify({"errore": e.messaggio}), e.codice


# ----------------------------------------------------------------------- database
def get_db():
    """Una connessione per richiesta, riusata e chiusa a fine richiesta."""
    if "db" not in g:
        # isolation_level=None: le transazioni (BEGIN/COMMIT) le gestisco io
        g.db = sqlite3.connect(DB_PATH, isolation_level=None)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    """Crea le tabelle dallo schema, solo se il database è nuovo."""
    db = sqlite3.connect(DB_PATH)
    esiste = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='prenotazioni'"
    ).fetchone()
    if not esiste:
        percorso = next(p for p in SCHEMA_PATHS if os.path.exists(p))
        with open(percorso, encoding="utf-8") as f:
            db.executescript(f.read())
    db.close()


def rows(cur):
    return [dict(r) for r in cur.fetchall()]


def formato(dt):
    """datetime -> stringa ISO senza secondi, come viene salvata nel database."""
    return dt.isoformat(timespec="minutes")


def parse_dt(valore):
    try:
        return datetime.fromisoformat(valore)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------- logica di disponibilità
def posti_liberi_minimi(db, spazio_id, inizio, fine):
    """Posti che restano liberi, nel caso peggiore, in tutto l'intervallo [inizio, fine).

    Non basta sommare i posti delle prenotazioni sovrapposte: due prenotazioni che
    non si sovrappongono tra loro non occupano mai i posti nello stesso momento.
    L'occupazione cambia solo quando una prenotazione INIZIA, quindi basta
    controllarla all'inizio dell'intervallo e a ogni inizio che cade al suo interno.
    """
    capienza = db.execute("SELECT capienza FROM spazi WHERE id = ?", (spazio_id,)).fetchone()["capienza"]
    sovrapposte = db.execute(
        "SELECT inizio, fine, posti FROM prenotazioni"
        " WHERE spazio_id = ? AND stato IN ('attiva', 'in_corso')"
        " AND inizio < ? AND fine > ?",
        (spazio_id, fine, inizio),
    ).fetchall()
    istanti = {inizio} | {p["inizio"] for p in sovrapposte if p["inizio"] > inizio}
    occupazione_max = max(
        sum(p["posti"] for p in sovrapposte if p["inizio"] <= t < p["fine"]) for t in istanti
    )
    return capienza - occupazione_max


def utente_occupato(db, utente_id, inizio, fine):
    """L'utente ha già una prenotazione che si sovrappone a questo intervallo?"""
    r = db.execute(
        "SELECT 1 FROM prenotazioni p JOIN partecipanti pa ON pa.prenotazione_id = p.id"
        " WHERE pa.utente_id = ? AND p.stato IN ('attiva', 'in_corso')"
        " AND p.inizio < ? AND p.fine > ? LIMIT 1",
        (utente_id, fine, inizio),
    ).fetchone()
    return r is not None


def prenotazioni_del_giorno(db, utente_id, giorno):
    """Quante prenotazioni non annullate ha l'utente nel giorno 'AAAA-MM-GG'."""
    return db.execute(
        "SELECT COUNT(*) FROM prenotazioni p JOIN partecipanti pa ON pa.prenotazione_id = p.id"
        " WHERE pa.utente_id = ? AND p.stato != 'annullata' AND substr(p.inizio, 1, 10) = ?",
        (utente_id, giorno),
    ).fetchone()[0]


def utente_corrente(db):
    """L'utente arriva dalla sessione (cookie firmato). Solo in modalità di prova vale anche X-Utente-Id."""
    uid = str(session.get("utente_id") or (request.headers.get("X-Utente-Id", "") if LOGIN_PROVA else ""))
    if not uid.isdigit():
        raise RegolaViolata("non autenticato", 401)
    utente = db.execute("SELECT * FROM utenti WHERE id = ?", (uid,)).fetchone()
    if not utente:
        raise RegolaViolata("utente non riconosciuto", 401)
    return utente


# --------------------------------------------------------------------------- API
# ------------------------------------------------ aggiornamenti in tempo reale (SSE)
# Per ogni biblioteca teniamo l'elenco delle code dei browser collegati. Quando una
# prenotazione cambia, mettiamo un messaggio nella coda di ciascuno. Funziona con UN solo
# processo del server: con più processi servirebbe un canale condiviso (es. Redis).
ascoltatori = {}   # biblioteca_id -> [queue.Queue, ...]
lock_ascoltatori = threading.Lock()


def avvisa(biblioteca_id):
    with lock_ascoltatori:
        for coda in ascoltatori.get(biblioteca_id, []):
            coda.put("aggiornamento")


def notifica_biblioteca(db, spazio_id):
    riga = db.execute("SELECT biblioteca_id FROM spazi WHERE id = ?", (spazio_id,)).fetchone()
    if riga:
        avvisa(riga["biblioteca_id"])


@app.get("/api/biblioteche/<int:bid>/eventi")
def eventi(bid):
    """Server-Sent Events: il browser tiene aperta questa richiesta e riceve i messaggi man mano."""
    def flusso():
        coda = queue.Queue()
        with lock_ascoltatori:
            ascoltatori.setdefault(bid, []).append(coda)
        try:
            yield "retry: 3000\n\n"            # se la connessione cade, il browser riprova dopo 3 s
            while True:
                try:
                    coda.get(timeout=20)
                    yield "data: aggiornamento\n\n"
                except queue.Empty:
                    yield ": ping\n\n"          # commento SSE: tiene viva la connessione
        finally:                                  # eseguito quando il browser chiude la pagina
            with lock_ascoltatori:
                ascoltatori[bid].remove(coda)
    return Response(flusso(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/biblioteche")
def lista_biblioteche():
    return jsonify(rows(get_db().execute("SELECT * FROM biblioteche ORDER BY nome")))


@app.get("/api/biblioteche/<int:bid>/spazi")
def lista_spazi(bid):
    """Spazi di una biblioteca con posti liberi ADESSO e il prossimo cambiamento.

    'prossimo_cambio' è il primo istante in cui la situazione cambia: o finisce una
    prenotazione in corso (si libera un posto) o ne inizia una futura (se ne occupa uno).
    Il qr_token NON è nella risposta: stampato sul tavolo, non deve essere ricavabile da remoto.
    """
    db = get_db()
    if not db.execute("SELECT 1 FROM biblioteche WHERE id = ?", (bid,)).fetchone():
        raise RegolaViolata("biblioteca non trovata", 404)
    adesso = formato(datetime.now())
    i_rich, f_rich = parse_dt(request.args.get("inizio")), parse_dt(request.args.get("fine"))
    risultato = []
    for s in rows(db.execute(
        "SELECT id, codice, tipo, capienza, pos_x, pos_y FROM spazi WHERE biblioteca_id = ? ORDER BY codice",
        (bid,),
    )):
        attive = db.execute(
            "SELECT inizio, fine, posti FROM prenotazioni"
            " WHERE spazio_id = ? AND stato IN ('attiva', 'in_corso') AND fine > ?",
            (s["id"], adesso),
        ).fetchall()
        in_corso = [p for p in attive if p["inizio"] <= adesso]
        cambi = [p["fine"] for p in in_corso] + [p["inizio"] for p in attive if p["inizio"] > adesso]
        s["posti_occupati"] = sum(p["posti"] for p in in_corso)
        s["posti_liberi"] = s["capienza"] - s["posti_occupati"]
        s["prossimo_cambio"] = min(cambi) if cambi else None
        if i_rich and f_rich and f_rich > i_rich:  # disponibilità nell'intervallo scelto
            s["posti_liberi_intervallo"] = posti_liberi_minimi(db, s["id"], formato(i_rich), formato(f_rich))
        risultato.append(s)
    return jsonify(risultato)


@app.post("/api/prenotazioni")
def crea_prenotazione():
    """Prenotazione singola (1 posto). I gruppi arrivano nello step successivo."""
    db = get_db()
    utente = utente_corrente(db)
    d = request.get_json(silent=True) or {}
    inizio, fine = parse_dt(d.get("inizio")), parse_dt(d.get("fine"))

    # --- controlli che non dipendono dagli altri dati: fuori dalla transazione
    if not (d.get("spazio_id") and inizio and fine):
        raise RegolaViolata("servono spazio_id, inizio e fine (formato ISO 8601)", 400)
    if fine <= inizio:
        raise RegolaViolata("la fine deve essere successiva all'inizio", 400)
    if inizio < datetime.now():
        raise RegolaViolata("non si può prenotare nel passato", 400)
    if inizio.date() != fine.date():
        raise RegolaViolata("la prenotazione deve iniziare e finire nello stesso giorno", 400)
    if fine - inizio > timedelta(hours=MAX_ORE_SINGOLO):
        raise RegolaViolata(f"durata massima: {MAX_ORE_SINGOLO} ore", 400)

    spazio = db.execute(
        "SELECT s.id, s.tipo, b.apertura, b.chiusura FROM spazi s"
        " JOIN biblioteche b ON b.id = s.biblioteca_id WHERE s.id = ?",
        (d["spazio_id"],),
    ).fetchone()
    if not spazio:
        raise RegolaViolata("spazio non trovato", 404)
    if spazio["tipo"] == "saletta":
        raise RegolaViolata("le salette sono riservate ai gruppi", 422)
    # 'HH:MM' si confronta correttamente come testo
    if not (spazio["apertura"] <= inizio.strftime("%H:%M") and fine.strftime("%H:%M") <= spazio["chiusura"]):
        raise RegolaViolata(
            f"fuori orario: la biblioteca è aperta {spazio['apertura']}-{spazio['chiusura']}", 422
        )

    i, f = formato(inizio), formato(fine)

    # --- controlli che dipendono da altre righe: dentro la transazione.
    # BEGIN IMMEDIATE blocca le altre scritture finché non finiamo.
    db.execute("BEGIN IMMEDIATE")
    try:
        if prenotazioni_del_giorno(db, utente["id"], i[:10]) >= MAX_PRENOTAZIONI_GIORNO:
            raise RegolaViolata(f"limite di {MAX_PRENOTAZIONI_GIORNO} prenotazioni al giorno raggiunto")
        if utente_occupato(db, utente["id"], i, f):
            raise RegolaViolata("hai già una prenotazione in quell'intervallo")
        if posti_liberi_minimi(db, spazio["id"], i, f) < 1:
            raise RegolaViolata("nessun posto libero in quell'intervallo")
        cur = db.execute(
            "INSERT INTO prenotazioni (spazio_id, organizzatore_id, tipo, posti, inizio, fine)"
            " VALUES (?, ?, 'singola', 1, ?, ?)",
            (spazio["id"], utente["id"], i, f),
        )
        db.execute(
            "INSERT INTO partecipanti (prenotazione_id, utente_id) VALUES (?, ?)",
            (cur.lastrowid, utente["id"]),
        )
        db.execute("COMMIT")
    except Exception:
        db.execute("ROLLBACK")
        raise
    notifica_biblioteca(db, spazio["id"])   # avvisa i browser che guardano questa biblioteca
    return jsonify({"id": cur.lastrowid}), 201


# ------------------------------------------------------------------ autenticazione
if LOGIN_GOOGLE:
    from authlib.integrations.flask_client import OAuth
    google = OAuth(app).register(
        name="google", client_id=GOOGLE_ID, client_secret=GOOGLE_SECRET,
        server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
        client_kwargs={"scope": "openid email profile"},
    )


@app.get("/api/config")
def config():
    return jsonify({"google": LOGIN_GOOGLE, "prova": LOGIN_PROVA})


@app.get("/api/me")
def me():
    u = utente_corrente(get_db())
    return jsonify({"id": u["id"], "nome": u["nome"], "ruolo": u["ruolo"]})


@app.get("/login/google")
def login_google():
    """Passo 1 (Authorization Code flow): rimanda l'utente alla pagina di login di Google."""
    if not LOGIN_GOOGLE:
        raise RegolaViolata("login Google non configurato", 404)
    return google.authorize_redirect(url_for("auth_google", _external=True))


@app.get("/auth/google")
def auth_google():
    """Passo 2: Google rimanda qui con un codice, che scambiamo con l'id token dell'utente."""
    if not LOGIN_GOOGLE:
        raise RegolaViolata("login Google non configurato", 404)
    info = google.authorize_access_token()["userinfo"]  # authlib verifica firma, scadenza e nonce
    email = (info.get("email") or "").lower()
    # il controllo del dominio si fa SUL SERVER, mai nel browser
    if not (info.get("email_verified") and email.endswith("@" + DOMINIO)):
        raise RegolaViolata("accesso consentito solo con l'account universitario", 403)
    db = get_db()
    u = db.execute("SELECT id FROM utenti WHERE email = ?", (email,)).fetchone()
    if u:
        uid = u["id"]
    else:  # primo accesso: registrazione automatica come studente
        uid = db.execute("INSERT INTO utenti (email, nome) VALUES (?, ?)", (email, info.get("name") or email)).lastrowid
    session["utente_id"] = uid
    return redirect("/")


@app.post("/api/login-prova")
def login_prova():
    if not LOGIN_PROVA:
        raise RegolaViolata("non disponibile", 404)
    d = request.get_json(silent=True) or {}
    u = get_db().execute("SELECT id FROM utenti WHERE id = ?", (d.get("utente_id"),)).fetchone()
    if not u:
        raise RegolaViolata("utente non trovato", 404)
    session["utente_id"] = u["id"]
    return jsonify({"ok": True})


@app.post("/api/logout")
def logout():
    session.clear()
    return jsonify({"ok": True})


@app.get("/api/utenti")
def lista_utenti():
    """Solo per il login di prova."""
    if not LOGIN_PROVA:
        raise RegolaViolata("non disponibile", 404)
    return jsonify(rows(get_db().execute("SELECT id, nome, ruolo FROM utenti ORDER BY id")))


@app.get("/api/prenotazioni/mie")
def mie_prenotazioni():
    db = get_db()
    utente = utente_corrente(db)
    return jsonify(rows(db.execute(
        "SELECT p.*, s.codice AS spazio_codice, b.nome AS biblioteca_nome FROM prenotazioni p"
        " JOIN partecipanti pa ON pa.prenotazione_id = p.id"
        " JOIN spazi s ON s.id = p.spazio_id JOIN biblioteche b ON b.id = s.biblioteca_id"
        " WHERE pa.utente_id = ? ORDER BY p.inizio",
        (utente["id"],),
    )))


@app.delete("/api/prenotazioni/<int:pid>")
def annulla_prenotazione(pid):
    """Annullamento (soft delete): la riga resta per lo storico, il posto torna libero."""
    db = get_db()
    utente = utente_corrente(db)
    p = db.execute("SELECT * FROM prenotazioni WHERE id = ?", (pid,)).fetchone()
    if not p or p["organizzatore_id"] != utente["id"]:
        raise RegolaViolata("prenotazione non trovata", 404)
    if p["stato"] != "attiva":
        raise RegolaViolata("si può annullare solo una prenotazione non ancora iniziata")
    db.execute("UPDATE prenotazioni SET stato = 'annullata' WHERE id = ?", (pid,))
    notifica_biblioteca(db, p["spazio_id"])
    return jsonify({"ok": True})


# ------------------------------------------------------- gestione (solo amministratori)
ORA = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def richiedi_admin(db):
    """Il controllo del ruolo sta SUL SERVER: nascondere il pulsante nel browser non protegge nulla."""
    u = utente_corrente(db)
    if u["ruolo"] != "admin":
        raise RegolaViolata("solo gli amministratori possono farlo", 403)
    return u


def dati_biblioteca(d):
    nome, dip = (d.get("nome") or "").strip(), (d.get("dipartimento") or "").strip()
    ap, ch = d.get("apertura") or "08:00", d.get("chiusura") or "22:00"
    if not nome or not dip:
        raise RegolaViolata("nome e dipartimento sono obbligatori", 400)
    if not (ORA.match(ap) and ORA.match(ch) and ap < ch):
        raise RegolaViolata("orari non validi: formato HH:MM, apertura prima della chiusura", 400)
    return nome, dip, (d.get("indirizzo") or "").strip(), ap, ch


def intero_o_none(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def dati_spazio(d):
    codice, cap = (d.get("codice") or "").strip(), intero_o_none(d.get("capienza")) or 0
    if not codice or d.get("tipo") not in ("tavolo", "saletta") or cap < 1:
        raise RegolaViolata("servono codice, tipo (tavolo o saletta) e capienza maggiore di 0", 400)
    return codice, d["tipo"], cap, intero_o_none(d.get("pos_x")), intero_o_none(d.get("pos_y"))


def prenotazioni_future(db, condizione, valore):
    """Prenotazioni non concluse. 'condizione' è una costante scritta nel codice, mai input dell'utente."""
    return db.execute(
        "SELECT COUNT(*) FROM prenotazioni p JOIN spazi s ON s.id = p.spazio_id WHERE " + condizione +
        " AND p.stato IN ('attiva', 'in_corso') AND p.fine > ?", (valore, formato(datetime.now()))).fetchone()[0]


@app.post("/api/biblioteche")
def crea_biblioteca():
    db = get_db(); richiedi_admin(db)
    cur = db.execute("INSERT INTO biblioteche (nome, dipartimento, indirizzo, apertura, chiusura)"
                     " VALUES (?, ?, ?, ?, ?)", dati_biblioteca(request.get_json(silent=True) or {}))
    return jsonify({"id": cur.lastrowid}), 201


@app.put("/api/biblioteche/<int:bid>")
def modifica_biblioteca(bid):
    db = get_db(); richiedi_admin(db)
    cur = db.execute("UPDATE biblioteche SET nome = ?, dipartimento = ?, indirizzo = ?, apertura = ?, chiusura = ?"
                     " WHERE id = ?", (*dati_biblioteca(request.get_json(silent=True) or {}), bid))
    if not cur.rowcount:
        raise RegolaViolata("biblioteca non trovata", 404)
    avvisa(bid)
    return jsonify({"ok": True})


@app.delete("/api/biblioteche/<int:bid>")
def elimina_biblioteca(bid):
    db = get_db(); richiedi_admin(db)
    if prenotazioni_future(db, "s.biblioteca_id = ?", bid):
        raise RegolaViolata("ci sono prenotazioni attive: annullale prima di eliminare", 409)
    if not db.execute("DELETE FROM biblioteche WHERE id = ?", (bid,)).rowcount:
        raise RegolaViolata("biblioteca non trovata", 404)
    return jsonify({"ok": True})


@app.post("/api/spazi")
def crea_spazio():
    db = get_db(); richiedi_admin(db)
    d = request.get_json(silent=True) or {}
    try:
        cur = db.execute("INSERT INTO spazi (biblioteca_id, codice, tipo, capienza, pos_x, pos_y, qr_token)"
                         " VALUES (?, ?, ?, ?, ?, ?, ?)",
                         (d.get("biblioteca_id"), *dati_spazio(d), secrets.token_urlsafe(12)))
    except sqlite3.IntegrityError:
        raise RegolaViolata("biblioteca inesistente o codice già usato in questa biblioteca", 409)
    avvisa(d["biblioteca_id"])
    return jsonify({"id": cur.lastrowid}), 201


@app.put("/api/spazi/<int:sid>")
def modifica_spazio(sid):
    db = get_db(); richiedi_admin(db)
    nuovo = dati_spazio(request.get_json(silent=True) or {})
    vecchio = db.execute("SELECT * FROM spazi WHERE id = ?", (sid,)).fetchone()
    if not vecchio:
        raise RegolaViolata("spazio non trovato", 404)
    if (vecchio["tipo"], vecchio["capienza"]) != (nuovo[1], nuovo[2]) and prenotazioni_future(db, "s.id = ?", sid):
        raise RegolaViolata("ci sono prenotazioni attive: tipo e capienza non si possono cambiare", 409)
    try:
        db.execute("UPDATE spazi SET codice = ?, tipo = ?, capienza = ?, pos_x = ?, pos_y = ? WHERE id = ?", (*nuovo, sid))
    except sqlite3.IntegrityError:
        raise RegolaViolata("codice già usato in questa biblioteca", 409)
    avvisa(vecchio["biblioteca_id"])
    return jsonify({"ok": True})


@app.delete("/api/spazi/<int:sid>")
def elimina_spazio(sid):
    db = get_db(); richiedi_admin(db)
    s = db.execute("SELECT biblioteca_id FROM spazi WHERE id = ?", (sid,)).fetchone()
    if not s:
        raise RegolaViolata("spazio non trovato", 404)
    if prenotazioni_future(db, "s.id = ?", sid):
        raise RegolaViolata("ci sono prenotazioni attive: annullale prima di eliminare", 409)
    db.execute("DELETE FROM spazi WHERE id = ?", (sid,))
    avvisa(s["biblioteca_id"])
    return jsonify({"ok": True})


@app.post("/api/admin/import")
def importa_csv():
    """Importa biblioteche e spazi da un CSV. Tutto o niente: se una riga è sbagliata non si salva nulla."""
    db = get_db(); richiedi_admin(db)
    testo = (request.get_json(silent=True) or {}).get("csv", "").lstrip("\ufeff")
    prima = testo.splitlines()[0] if testo.strip() else ""
    righe = list(csv.DictReader(io.StringIO(testo), delimiter=";" if prima.count(";") > prima.count(",") else ","))
    obbligatorie = {"biblioteca", "dipartimento", "codice", "tipo", "capienza"}
    if not righe or not obbligatorie <= set(righe[0]):
        raise RegolaViolata("file vuoto o colonne mancanti: servono " + ", ".join(sorted(obbligatorie)), 400)
    esito, errori, toccate = {"biblioteche_nuove": 0, "spazi_nuovi": 0, "spazi_gia_presenti": 0}, [], set()
    db.execute("BEGIN IMMEDIATE")
    try:
        for n, r in enumerate(righe, start=2):          # la riga 1 è l'intestazione
            try:
                dati = dati_biblioteca({"nome": r.get("biblioteca"), "dipartimento": r.get("dipartimento"),
                                        "indirizzo": r.get("indirizzo"), "apertura": r.get("apertura"), "chiusura": r.get("chiusura")})
                spazio = dati_spazio(r)
            except RegolaViolata as e:
                errori.append(f"riga {n}: {e.messaggio}"); continue
            b = db.execute("SELECT id FROM biblioteche WHERE nome = ? AND dipartimento = ?", dati[:2]).fetchone()
            if b:
                bid = b["id"]
            else:
                bid = db.execute("INSERT INTO biblioteche (nome, dipartimento, indirizzo, apertura, chiusura)"
                                 " VALUES (?, ?, ?, ?, ?)", dati).lastrowid
                esito["biblioteche_nuove"] += 1
            if db.execute("SELECT 1 FROM spazi WHERE biblioteca_id = ? AND codice = ?", (bid, spazio[0])).fetchone():
                esito["spazi_gia_presenti"] += 1
            else:
                db.execute("INSERT INTO spazi (biblioteca_id, codice, tipo, capienza, pos_x, pos_y, qr_token)"
                           " VALUES (?, ?, ?, ?, ?, ?, ?)", (bid, *spazio, secrets.token_urlsafe(12)))
                esito["spazi_nuovi"] += 1
            toccate.add(bid)
        if errori:
            raise RegolaViolata("importazione annullata, correggi il file:\n" + "\n".join(errori[:20]), 400)
        db.execute("COMMIT")
    except Exception:
        db.execute("ROLLBACK")
        raise
    for bid in toccate:
        avvisa(bid)
    return jsonify(esito)


if __name__ == "__main__":
    init_db()
    app.run(debug=True)