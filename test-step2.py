"""Test automatico dello Step 2: python test-step2.py"""
import os
import sqlite3
import tempfile
from datetime import datetime, timedelta

os.environ["TESINA_DB"] = os.path.join(tempfile.mkdtemp(), "test.db")
import app as A

A.init_db()
db = sqlite3.connect(A.DB_PATH)
db.execute("INSERT INTO biblioteche (nome, indirizzo, apertura, chiusura) VALUES ('Sci', 'Via Test 1', '08:00', '22:00')")
db.execute("INSERT INTO dipartimenti (nome) VALUES ('Ing')")
db.execute("INSERT INTO biblioteche_dipartimenti (biblioteca_id, dipartimento_id) VALUES (1, 1)")
db.execute("INSERT INTO spazi (biblioteca_id, codice, tipo, capienza, qr_token) VALUES (1, 'T1', 'tavolo', 4, 'q1')")
db.execute("INSERT INTO spazi (biblioteca_id, codice, tipo, capienza, qr_token) VALUES (1, 'S1', 'saletta', 8, 'q2')")
for n in range(1, 9):
    db.execute("INSERT INTO utenti (email, nome) VALUES (?, ?)", (f"u{n}@uni.it", f"U{n}"))
db.commit()

c = A.app.test_client()
domani = (datetime.now() + timedelta(days=1)).replace(minute=0, second=0, microsecond=0)
def ora(h, m=0):
    return domani.replace(hour=h, minute=m).isoformat(timespec="minutes")
def prenota(utente, spazio, h1, h2, m1=0, m2=0):
    return c.post("/api/prenotazioni", headers={"X-Utente-Id": str(utente)},
                  json={"spazio_id": spazio, "inizio": ora(h1, m1), "fine": ora(h2, m2)})
def verifica(nome, risposta, atteso):
    ok = risposta.status_code == atteso
    print(("OK  " if ok else "FAIL"), nome, "->", risposta.status_code, risposta.get_json())
    assert ok

verifica("prenotazione valida", prenota(1, 1, 9, 11), 201)
verifica("stessa persona, intervallo sovrapposto", prenota(1, 1, 10, 12), 409)
verifica("saletta come singolo", prenota(2, 2, 9, 10), 422)
verifica("durata 4 ore", prenota(2, 1, 9, 13), 400)
verifica("prima dell'apertura", prenota(2, 1, 7, 8), 422)
verifica("dopo la chiusura", prenota(2, 1, 21, 23), 422)
verifica("senza utente", c.post("/api/prenotazioni", json={}), 401)

# limite di 2 al giorno: la terza prenotazione dello stesso giorno viene rifiutata
verifica("seconda del giorno", prenota(1, 1, 12, 13), 201)
verifica("terza del giorno", prenota(1, 1, 15, 16), 409)

# capienza 4: utente 1 occupa già 1 posto 9-11, altri 3 posti liberi
verifica("utente 2 su T1", prenota(2, 1, 9, 11), 201)
verifica("utente 3 su T1", prenota(3, 1, 9, 11), 201)
verifica("utente 4 su T1", prenota(4, 1, 9, 11), 201)
verifica("quinto su T1: tavolo pieno", prenota(5, 1, 10, 11), 409)
verifica("adiacente, dopo le 11: libero", prenota(5, 1, 11, 12), 201)

# annullamento: il posto torna libero
mie = c.get("/api/prenotazioni/mie", headers={"X-Utente-Id": "4"}).get_json()
verifica("annulla", c.delete(f"/api/prenotazioni/{mie[0]['id']}", headers={"X-Utente-Id": "4"}), 200)
verifica("ora il quinto può prenotare", prenota(6, 1, 10, 11), 201)
verifica("annullare di nuovo", c.delete(f"/api/prenotazioni/{mie[0]['id']}", headers={"X-Utente-Id": "4"}), 409)

# l'elenco spazi non espone il qr_token
spazi = c.get("/api/biblioteche/1/spazi").get_json()
assert all("qr_token" not in s for s in spazi)
print("OK   elenco spazi senza qr_token:", [(s["codice"], s["posti_liberi"]) for s in spazi])

# controllo di capienza ESATTO (esempio dove sommare i posti darebbe un falso rifiuto):
# capienza 4; A = 3 posti 14:00-15:00, B = 3 posti 16:00-17:00, C = 1 posto 14:00-17:00
db.execute("INSERT INTO prenotazioni (spazio_id, organizzatore_id, tipo, posti, inizio, fine) VALUES (1, 7, 'gruppo', 3, ?, ?)", (ora(14), ora(15)))
db.execute("INSERT INTO prenotazioni (spazio_id, organizzatore_id, tipo, posti, inizio, fine) VALUES (1, 8, 'gruppo', 3, ?, ?)", (ora(16), ora(17)))
db.commit()
conn = sqlite3.connect(A.DB_PATH); conn.row_factory = sqlite3.Row
liberi = A.posti_liberi_minimi(conn, 1, ora(14), ora(17))
print("OK   posti liberi minimi 14-17 (A e B non si sovrappongono):", liberi)
assert liberi == 1   # la somma darebbe 4-6 = -2 e rifiuterebbe una prenotazione valida
print("\nTutti i test superati.")