"""Carica biblioteche e spazi da un file CSV direttamente nel database, senza usare l'app.
Uso: python carica_dati.py esempio_biblioteche.csv
Si può rilanciare: ciò che esiste già non viene duplicato. Se una riga è sbagliata non salva nulla."""
import csv
import secrets
import sqlite3
import sys

import app as A

A.init_db()
db = sqlite3.connect(A.DB_PATH)
db.row_factory = sqlite3.Row
righe = open(sys.argv[1], encoding="utf-8-sig").read().splitlines()
delim = ";" if righe[0].count(";") > righe[0].count(",") else ","
nuove, spazi = 0, 0
for n, r in enumerate(csv.DictReader(righe, delimiter=delim), start=2):
    try:
        dati = A.dati_biblioteca({"nome": r.get("biblioteca"), "dipartimento": r.get("dipartimento"),
                                  "indirizzo": r.get("indirizzo"), "apertura": r.get("apertura"), "chiusura": r.get("chiusura")})
        spazio = A.dati_spazio(r)
    except A.RegolaViolata as e:
        sys.exit(f"Riga {n}: {e.messaggio}. Non è stato salvato nulla.")
    b = db.execute("SELECT id FROM biblioteche WHERE nome = ? AND dipartimento = ?", dati[:2]).fetchone()
    if b:
        bid = b["id"]
    else:
        bid = db.execute("INSERT INTO biblioteche (nome, dipartimento, indirizzo, apertura, chiusura) VALUES (?, ?, ?, ?, ?)", dati).lastrowid
        nuove += 1
    if not db.execute("SELECT 1 FROM spazi WHERE biblioteca_id = ? AND codice = ?", (bid, spazio[0])).fetchone():
        db.execute("INSERT INTO spazi (biblioteca_id, codice, tipo, capienza, pos_x, pos_y, qr_token) VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (bid, *spazio, secrets.token_urlsafe(12)))
        spazi += 1
db.commit()
print(f"Fatto: {nuove} biblioteche nuove, {spazi} spazi nuovi.")