"""Step 2 -> Step 8 - Backend: disponibilità degli spazi, prenotazioni singole/gruppo,
check-in, scadenze/no-show e QR code di biblioteca.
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
MAX_ORE_SINGOLO = 3            # durata massima di una prenotazione singola
MAX_ORE_GRUPPO = 4             # durata massima di una prenotazione di gruppo
MAX_PRENOTAZIONI_GIORNO = 2    # prenotazioni al giorno per utente (le annullate/scadute non contano)
TOLLERANZA_CHECKIN_MINUTI = 15 # minuti dopo l'inizio oltre cui una prenotazione non confermata scade

app = Flask(__name__)

# ------------------------------------------------------------ configurazione login
app.secret_key = os.environ.get("SECRET_KEY", "solo-sviluppo-cambiami")
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")
GOOGLE_ID = os.environ.get("GOOGLE_CLIENT_ID")
GOOGLE_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET")
DOMINIO = os.environ.get("DOMINIO_UNIVERSITARIO", "").lower()
ADMIN_EMAIL = (os.environ.get("ADMIN_EMAIL") or "").strip().lower()
LOGIN_GOOGLE = bool(GOOGLE_ID and GOOGLE_SECRET and DOMINIO)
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


def _normalizza_dipartimenti(valore):
    if isinstance(valore, list):
        parti = valore
    else:
        parti = str(valore or "").split("|")
    puliti = []
    visti = set()
    for p in parti:
        nome = p.strip()
        if nome and nome not in visti:
            visti.add(nome)
            puliti.append(nome)
    return puliti


def _collega_dipartimenti(db, biblioteca_id, dipartimenti, sostituisci=False):
    if sostituisci:
        db.execute("DELETE FROM biblioteche_dipartimenti WHERE biblioteca_id = ?", (biblioteca_id,))
    for nome_dip in dipartimenti:
        riga = db.execute("SELECT id FROM dipartimenti WHERE nome = ?", (nome_dip,)).fetchone()
        if riga:
            did = riga["id"]
        else:
            did = db.execute("INSERT INTO dipartimenti (nome) VALUES (?)", (nome_dip,)).lastrowid
        db.execute(
            "INSERT OR IGNORE INTO biblioteche_dipartimenti (biblioteca_id, dipartimento_id) VALUES (?, ?)",
            (biblioteca_id, did),
        )


def _arricchisci_biblioteche(db, righe_bib):
    risultato = []
    for b in righe_bib:
        item = dict(b)
        dips = [
            r["nome"]
            for r in db.execute(
                "SELECT d.nome FROM dipartimenti d"
                " JOIN biblioteche_dipartimenti bd ON bd.dipartimento_id = d.id"
                " WHERE bd.biblioteca_id = ? ORDER BY d.nome",
                (item["id"],),
            ).fetchall()
        ]
        item["dipartimenti"] = dips
        item["dipartimento"] = " | ".join(dips)
        risultato.append(item)
    return risultato


# ---------------------------------------------------------- logica di disponibilità e stati
ascoltatori = {}
lock_ascoltatori = threading.Lock()


def avvisa(biblioteca_id):
    with lock_ascoltatori:
        for coda in ascoltatori.get(biblioteca_id, []):
            coda.put("aggiornamento")


def notifica_biblioteca(db, spazio_id):
    riga = db.execute("SELECT biblioteca_id FROM spazi WHERE id = ?", (spazio_id,)).fetchone()
    if riga:
        avvisa(riga["biblioteca_id"])


def aggiorna_stati_prenotazioni(db):
    """Aggiorna automaticamente prenotazioni scadute (no-show oltre tolleranza) e concluse."""
    adesso_dt = datetime.now()
    adesso_str = formato(adesso_dt)
    limite_no_show = formato(adesso_dt - timedelta(minutes=TOLLERANZA_CHECKIN_MINUTI))

    scadute = db.execute(
        "SELECT id, spazio_id FROM prenotazioni"
        " WHERE stato = 'attiva' AND inizio <= ?",
        (limite_no_show,),
    ).fetchall()
    if scadute:
        spazi_toccati = {r["spazio_id"] for r in scadute}
        db.execute(
            "UPDATE prenotazioni SET stato = 'scaduta'"
            " WHERE stato = 'attiva' AND inizio <= ?",
            (limite_no_show,),
        )
        for sid in spazi_toccati:
            notifica_biblioteca(db, sid)

    concluse = db.execute(
        "SELECT id, spazio_id FROM prenotazioni"
        " WHERE stato IN ('attiva', 'in_corso') AND fine <= ?",
        (adesso_str,),
    ).fetchall()
    if concluse:
        spazi_toccati = {r["spazio_id"] for r in concluse}
        db.execute(
            "UPDATE prenotazioni SET stato = 'conclusa'"
            " WHERE stato IN ('attiva', 'in_corso') AND fine <= ?",
            (adesso_str,),
        )
        for sid in spazi_toccati:
            notifica_biblioteca(db, sid)


def posti_liberi_minimi(db, spazio_id, inizio, fine):
    """Posti che restano liberi, nel caso peggiore, in tutto l'intervallo [inizio, fine)."""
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
    """Quante prenotazioni attive/in corso/concluse ha l'utente nel giorno 'AAAA-MM-GG'."""
    return db.execute(
        "SELECT COUNT(*) FROM prenotazioni p JOIN partecipanti pa ON pa.prenotazione_id = p.id"
        " WHERE pa.utente_id = ? AND p.stato IN ('attiva', 'in_corso', 'conclusa')"
        " AND substr(p.inizio, 1, 10) = ?",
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
@app.get("/api/biblioteche/<int:bid>/eventi")
def eventi(bid):
    def flusso():
        coda = queue.Queue()
        with lock_ascoltatori:
            ascoltatori.setdefault(bid, []).append(coda)
        try:
            yield "retry: 3000\n\n"
            while True:
                try:
                    coda.get(timeout=20)
                    yield "data: aggiornamento\n\n"
                except queue.Empty:
                    yield ": ping\n\n"
        finally:
            with lock_ascoltatori:
                ascoltatori[bid].remove(coda)
    return Response(flusso(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/biblioteche")
def lista_biblioteche():
    db = get_db()
    aggiorna_stati_prenotazioni(db)
    righe = db.execute("SELECT * FROM biblioteche ORDER BY nome").fetchall()
    return jsonify(_arricchisci_biblioteche(db, righe))


@app.get("/api/biblioteche/<int:bid>/spazi")
def lista_spazi(bid):
    """Spazi di una biblioteca con posti liberi ADESSO e nell'intervallo richiesto."""
    db = get_db()
    aggiorna_stati_prenotazioni(db)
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
        if i_rich and f_rich and f_rich > i_rich:
            s["posti_liberi_intervallo"] = posti_liberi_minimi(db, s["id"], formato(i_rich), formato(f_rich))
        risultato.append(s)
    return jsonify(risultato)


@app.post("/api/prenotazioni")
def crea_prenotazione():
    """Prenotazione singola o di gruppo (su tavolo o saletta, riservata agli studenti)."""
    db = get_db()
    aggiorna_stati_prenotazioni(db)
    utente = utente_corrente(db)
    if utente["ruolo"] == "admin":
        raise RegolaViolata("l'account amministratore non può effettuare prenotazioni", 403)
    d = request.get_json(silent=True) or {}
    inizio, fine = parse_dt(d.get("inizio")), parse_dt(d.get("fine"))

    try:
        posti = int(d.get("posti", 1))
    except (TypeError, ValueError):
        posti = 0

    if not (d.get("spazio_id") and inizio and fine):
        raise RegolaViolata("servono spazio_id, inizio e fine (formato ISO 8601)", 400)
    if posti < 1:
        raise RegolaViolata("il numero di posti deve essere almeno 1", 400)
    if fine <= inizio:
        raise RegolaViolata("la fine deve essere successiva all'inizio", 400)
    if inizio < datetime.now():
        raise RegolaViolata("non si può prenotare nel passato", 400)
    if inizio.date() != fine.date():
        raise RegolaViolata("la prenotazione deve iniziare e finire nello stesso giorno", 400)

    tipo_pren = "gruppo" if posti > 1 else "singola"
    max_ore = MAX_ORE_GRUPPO if tipo_pren == "gruppo" else MAX_ORE_SINGOLO
    if fine - inizio > timedelta(hours=max_ore):
        raise RegolaViolata(f"durata massima per prenotazione {tipo_pren}: {max_ore} ore", 400)

    spazio = db.execute(
        "SELECT s.id, s.tipo, s.capienza, b.apertura, b.chiusura FROM spazi s"
        " JOIN biblioteche b ON b.id = s.biblioteca_id WHERE s.id = ?",
        (d["spazio_id"],),
    ).fetchone()
    if not spazio:
        raise RegolaViolata("spazio non trovato", 404)
    if posti > spazio["capienza"]:
        raise RegolaViolata(f"la capienza massima dello spazio è {spazio['capienza']} posti", 422)
    if not (spazio["apertura"] <= inizio.strftime("%H:%M") and fine.strftime("%H:%M") <= spazio["chiusura"]):
        raise RegolaViolata(
            f"fuori orario: la biblioteca è aperta {spazio['apertura']}-{spazio['chiusura']}", 422
        )

    i, f = formato(inizio), formato(fine)

    db.execute("BEGIN IMMEDIATE")
    try:
        if prenotazioni_del_giorno(db, utente["id"], i[:10]) >= MAX_PRENOTAZIONI_GIORNO:
            raise RegolaViolata(f"limite di {MAX_PRENOTAZIONI_GIORNO} prenotazioni al giorno raggiunto")
        if utente_occupato(db, utente["id"], i, f):
            raise RegolaViolata("hai già una prenotazione in quell'intervallo")
        if posti_liberi_minimi(db, spazio["id"], i, f) < posti:
            raise RegolaViolata("posti insufficienti in quell'intervallo")
        cur = db.execute(
            "INSERT INTO prenotazioni (spazio_id, organizzatore_id, tipo, posti, inizio, fine)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (spazio["id"], utente["id"], tipo_pren, posti, i, f),
        )
        db.execute(
            "INSERT INTO partecipanti (prenotazione_id, utente_id) VALUES (?, ?)",
            (cur.lastrowid, utente["id"]),
        )
        db.execute("COMMIT")
    except Exception:
        db.execute("ROLLBACK")
        raise
    notifica_biblioteca(db, spazio["id"])
    return jsonify({"id": cur.lastrowid, "tipo": tipo_pren, "posti": posti}), 201


@app.post("/api/prenotazioni/<int:pid>/checkin")
def checkin_prenotazione(pid):
    """Conferma la presenza per una prenotazione attiva entro la finestra di tolleranza."""
    db = get_db()
    aggiorna_stati_prenotazioni(db)
    utente = utente_corrente(db)
    p = db.execute("SELECT * FROM prenotazioni WHERE id = ?", (pid,)).fetchone()
    if not p or p["organizzatore_id"] != utente["id"]:
        raise RegolaViolata("prenotazione non trovata", 404)
    if p["stato"] == "scaduta":
        raise RegolaViolata("la prenotazione è scaduta perché non confermata in tempo")
    if p["stato"] != "attiva":
        raise RegolaViolata("il check-in è disponibile solo per prenotazioni attive")

    adesso_dt = datetime.now()
    inizio_dt = parse_dt(p["inizio"])
    fine_dt = parse_dt(p["fine"])
    if inizio_dt and adesso_dt > inizio_dt + timedelta(minutes=TOLLERANZA_CHECKIN_MINUTI):
        db.execute("UPDATE prenotazioni SET stato = 'scaduta' WHERE id = ?", (pid,))
        notifica_biblioteca(db, p["spazio_id"])
        raise RegolaViolata("tolleranza di check-in superata: prenotazione passata a scaduta")
    if fine_dt and adesso_dt >= fine_dt:
        db.execute("UPDATE prenotazioni SET stato = 'conclusa' WHERE id = ?", (pid,))
        notifica_biblioteca(db, p["spazio_id"])
        raise RegolaViolata("la fascia oraria è già terminata")

    db.execute("UPDATE prenotazioni SET stato = 'in_corso' WHERE id = ?", (pid,))
    notifica_biblioteca(db, p["spazio_id"])
    return jsonify({"ok": True, "stato": "in_corso"})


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
    return jsonify({
        "google": LOGIN_GOOGLE,
        "prova": LOGIN_PROVA,
        "tolleranza_checkin_minuti": TOLLERANZA_CHECKIN_MINUTI,
    })


@app.get("/api/me")
def me():
    u = utente_corrente(get_db())
    return jsonify({"id": u["id"], "nome": u["nome"], "ruolo": u["ruolo"]})


@app.get("/login/google")
def login_google():
    if not LOGIN_GOOGLE:
        raise RegolaViolata("login Google non configurato", 404)
    return google.authorize_redirect(url_for("auth_google", _external=True))


@app.get("/auth/google")
def auth_google():
    if not LOGIN_GOOGLE:
        raise RegolaViolata("login Google non configurato", 404)
    info = google.authorize_access_token()["userinfo"]
    email = (info.get("email") or "").lower()
    if not info.get("email_verified"):
        raise RegolaViolata("email Google non verificata", 403)

    e_admin = bool(ADMIN_EMAIL and email == ADMIN_EMAIL)
    e_universitaria = bool(DOMINIO and email.endswith("@" + DOMINIO))
    if not (e_admin or e_universitaria):
        raise RegolaViolata("accesso consentito solo con l'account universitario o admin autorizzato", 403)

    ruolo_iniziale = "admin" if e_admin else "studente"
    db = get_db()
    u = db.execute("SELECT id, ruolo FROM utenti WHERE email = ?", (email,)).fetchone()
    if u:
        uid = u["id"]
        if e_admin and u["ruolo"] != "admin":
            db.execute("UPDATE utenti SET ruolo = 'admin' WHERE id = ?", (uid,))
    else:
        uid = db.execute(
            "INSERT INTO utenti (email, nome, ruolo) VALUES (?, ?, ?)",
            (email, info.get("name") or email, ruolo_iniziale),
        ).lastrowid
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
    if not LOGIN_PROVA:
        raise RegolaViolata("non disponibile", 404)
    return jsonify(rows(get_db().execute("SELECT id, nome, ruolo FROM utenti ORDER BY id")))


@app.get("/api/prenotazioni/mie")
def mie_prenotazioni():
    db = get_db()
    aggiorna_stati_prenotazioni(db)
    utente = utente_corrente(db)
    return jsonify(rows(db.execute(
        "SELECT p.*, s.codice AS spazio_codice, s.tipo AS spazio_tipo, b.nome AS biblioteca_nome"
        " FROM prenotazioni p"
        " JOIN partecipanti pa ON pa.prenotazione_id = p.id"
        " JOIN spazi s ON s.id = p.spazio_id JOIN biblioteche b ON b.id = s.biblioteca_id"
        " WHERE pa.utente_id = ? ORDER BY p.inizio",
        (utente["id"],),
    )))


@app.delete("/api/prenotazioni/<int:pid>")
def annulla_prenotazione(pid):
    db = get_db()
    aggiorna_stati_prenotazioni(db)
    utente = utente_corrente(db)
    p = db.execute("SELECT * FROM prenotazioni WHERE id = ?", (pid,)).fetchone()
    if not p or p["organizzatore_id"] != utente["id"]:
        raise RegolaViolata("prenotazione non trovata", 404)
    if p["stato"] != "attiva":
        raise RegolaViolata("si può annullare solo una prenotazione attiva non ancora iniziata o non scaduta")
    db.execute("UPDATE prenotazioni SET stato = 'annullata' WHERE id = ?", (pid,))
    notifica_biblioteca(db, p["spazio_id"])
    return jsonify({"ok": True})


# ------------------------------------------------------- gestione (solo amministratori)
ORA = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def richiedi_admin(db):
    u = utente_corrente(db)
    if u["ruolo"] != "admin":
        raise RegolaViolata("solo gli amministratori possono farlo", 403)
    return u


def dati_biblioteca(d):
    nome = (d.get("nome") or "").strip()
    raw_dip = d.get("dipartimenti") if d.get("dipartimenti") is not None else d.get("dipartimento")
    dips = _normalizza_dipartimenti(raw_dip)
    ap, ch = d.get("apertura") or "08:00", d.get("chiusura") or "22:00"
    if not nome or not dips:
        raise RegolaViolata("nome e almeno un dipartimento sono obbligatori", 400)
    if not (ORA.match(ap) and ORA.match(ch) and ap < ch):
        raise RegolaViolata("orari non validi: formato HH:MM, apertura prima della chiusura", 400)
    return nome, dips, (d.get("indirizzo") or "").strip(), ap, ch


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
    return db.execute(
        "SELECT COUNT(*) FROM prenotazioni p JOIN spazi s ON s.id = p.spazio_id WHERE " + condizione +
        " AND p.stato IN ('attiva', 'in_corso') AND p.fine > ?", (valore, formato(datetime.now()))).fetchone()[0]


@app.get("/api/admin/prenotazioni")
def admin_prenotazioni():
    """Elenco prenotazioni per il monitoraggio dell'amministratore."""
    db = get_db()
    aggiorna_stati_prenotazioni(db)
    richiedi_admin(db)
    bid = request.args.get("biblioteca_id", "").strip()
    stato = request.args.get("stato", "").strip()
    sql = (
        "SELECT p.id, p.tipo, p.posti, p.inizio, p.fine, p.stato,"
        " s.codice AS spazio_codice, s.tipo AS spazio_tipo,"
        " b.id AS biblioteca_id, b.nome AS biblioteca_nome,"
        " u.nome AS organizzatore_nome, u.email AS organizzatore_email"
        " FROM prenotazioni p"
        " JOIN spazi s ON s.id = p.spazio_id"
        " JOIN biblioteche b ON b.id = s.biblioteca_id"
        " JOIN utenti u ON u.id = p.organizzatore_id"
        " WHERE 1=1"
    )
    params = []
    if bid.isdigit():
        sql += " AND b.id = ?"
        params.append(int(bid))
    if stato:
        sql += " AND p.stato = ?"
        params.append(stato)
    sql += " ORDER BY p.inizio DESC, p.id DESC LIMIT 100"
    return jsonify(rows(db.execute(sql, params)))


@app.post("/api/biblioteche")
def crea_biblioteca():
    db = get_db()
    richiedi_admin(db)
    nome, dips, ind, ap, ch = dati_biblioteca(request.get_json(silent=True) or {})
    db.execute("BEGIN IMMEDIATE")
    try:
        try:
            cur = db.execute(
                "INSERT INTO biblioteche (nome, indirizzo, apertura, chiusura) VALUES (?, ?, ?, ?)",
                (nome, ind, ap, ch),
            )
        except sqlite3.IntegrityError:
            raise RegolaViolata("esiste già una biblioteca con questo nome", 409)
        bid = cur.lastrowid
        _collega_dipartimenti(db, bid, dips, sostituisci=False)
        db.execute("COMMIT")
    except Exception:
        db.execute("ROLLBACK")
        raise
    return jsonify({"id": bid}), 201


@app.put("/api/biblioteche/<int:bid>")
def modifica_biblioteca(bid):
    db = get_db()
    richiedi_admin(db)
    nome, dips, ind, ap, ch = dati_biblioteca(request.get_json(silent=True) or {})
    db.execute("BEGIN IMMEDIATE")
    try:
        try:
            cur = db.execute(
                "UPDATE biblioteche SET nome = ?, indirizzo = ?, apertura = ?, chiusura = ? WHERE id = ?",
                (nome, ind, ap, ch, bid),
            )
        except sqlite3.IntegrityError:
            raise RegolaViolata("esiste già una biblioteca con questo nome", 409)
        if not cur.rowcount:
            raise RegolaViolata("biblioteca non trovata", 404)
        _collega_dipartimenti(db, bid, dips, sostituisci=True)
        db.execute("COMMIT")
    except Exception:
        db.execute("ROLLBACK")
        raise
    avvisa(bid)
    return jsonify({"ok": True})


@app.delete("/api/biblioteche/<int:bid>")
def elimina_biblioteca(bid):
    db = get_db()
    aggiorna_stati_prenotazioni(db)
    richiedi_admin(db)
    if prenotazioni_future(db, "s.biblioteca_id = ?", bid):
        raise RegolaViolata("ci sono prenotazioni attive: annullale prima di eliminare", 409)
    if not db.execute("DELETE FROM biblioteche WHERE id = ?", (bid,)).rowcount:
        raise RegolaViolata("biblioteca non trovata", 404)
    return jsonify({"ok": True})


@app.post("/api/spazi")
def crea_spazio():
    db = get_db()
    richiedi_admin(db)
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
    db = get_db()
    aggiorna_stati_prenotazioni(db)
    richiedi_admin(db)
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
    db = get_db()
    aggiorna_stati_prenotazioni(db)
    richiedi_admin(db)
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
    db = get_db()
    richiedi_admin(db)
    testo = (request.get_json(silent=True) or {}).get("csv", "").lstrip("\ufeff")
    prima = testo.splitlines()[0] if testo.strip() else ""
    righe = list(csv.DictReader(io.StringIO(testo), delimiter=";" if prima.count(";") > prima.count(",") else ","))
    if not righe:
        raise RegolaViolata("file vuoto o colonne mancanti", 400)
    colonne = set(righe[0])
    ha_dip = ("dipartimenti" in colonne) or ("dipartimento" in colonne)
    obbligatorie = {"biblioteca", "codice", "tipo", "capienza"}
    if not ha_dip or not (obbligatorie <= colonne):
        raise RegolaViolata("colonne mancanti: servono biblioteca, dipartimenti (o dipartimento), codice, tipo, capienza", 400)

    esito, errori, toccate = {"biblioteche_nuove": 0, "spazi_nuovi": 0, "spazi_gia_presenti": 0}, [], set()
    db.execute("BEGIN IMMEDIATE")
    try:
        for n, r in enumerate(righe, start=2):
            try:
                nome_bib, dips, ind, ap, ch = dati_biblioteca({
                    "nome": r.get("biblioteca"),
                    "dipartimenti": r.get("dipartimenti") if "dipartimenti" in r else r.get("dipartimento"),
                    "indirizzo": r.get("indirizzo"),
                    "apertura": r.get("apertura"),
                    "chiusura": r.get("chiusura"),
                })
                spazio = dati_spazio(r)
            except RegolaViolata as e:
                errori.append(f"riga {n}: {e.messaggio}")
                continue

            b = db.execute("SELECT id FROM biblioteche WHERE nome = ?", (nome_bib,)).fetchone()
            if b:
                bid = b["id"]
            else:
                bid = db.execute(
                    "INSERT INTO biblioteche (nome, indirizzo, apertura, chiusura) VALUES (?, ?, ?, ?)",
                    (nome_bib, ind, ap, ch),
                ).lastrowid
                esito["biblioteche_nuove"] += 1

            _collega_dipartimenti(db, bid, dips, sostituisci=False)

            if db.execute("SELECT 1 FROM spazi WHERE biblioteca_id = ? AND codice = ?", (bid, spazio[0])).fetchone():
                esito["spazi_gia_presenti"] += 1
            else:
                db.execute(
                    "INSERT INTO spazi (biblioteca_id, codice, tipo, capienza, pos_x, pos_y, qr_token)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (bid, *spazio, secrets.token_urlsafe(12)),
                )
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