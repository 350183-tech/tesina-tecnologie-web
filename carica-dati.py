"""Carica biblioteche e spazi da un file CSV direttamente nel database, senza usare l'app.
Uso: python carica-dati.py biblioteche-unimore.csv
Si può rilanciare: ciò che esiste già non viene duplicato. Se una riga è sbagliata non salva nulla."""
import csv
import secrets
import sqlite3
import sys

import app as A

if len(sys.argv) < 2:
    sys.exit("Uso: python carica-dati.py <file.csv>")

A.init_db()
db = sqlite3.connect(A.DB_PATH, isolation_level=None)
db.row_factory = sqlite3.Row
db.execute("PRAGMA foreign_keys = ON")

righe = open(sys.argv[1], encoding="utf-8-sig").read().splitlines()
if not righe:
    sys.exit("File CSV vuoto.")

delim = ";" if righe[0].count(";") > righe[0].count(",") else ","
lettore = list(csv.DictReader(righe, delimiter=delim))
if not lettore:
    sys.exit("Nessuna riga di dati nel CSV.")

colonne = set(lettore[0])
if not ({"biblioteca", "codice", "tipo", "capienza"} <= colonne) or not ({"dipartimenti", "dipartimento"} & colonne):
    sys.exit("Colonne obbligatorie mancanti: biblioteca, dipartimenti (o dipartimento), codice, tipo, capienza.")

nuove_bib, nuovi_spazi = 0, 0
db.execute("BEGIN IMMEDIATE")
try:
    for n, r in enumerate(lettore, start=2):
        try:
            nome_bib, dips, ind, ap, ch = A.dati_biblioteca({
                "nome": r.get("biblioteca"),
                "dipartimenti": r.get("dipartimenti") if "dipartimenti" in r else r.get("dipartimento"),
                "indirizzo": r.get("indirizzo"),
                "apertura": r.get("apertura"),
                "chiusura": r.get("chiusura"),
            })
            spazio = A.dati_spazio(r)
        except A.RegolaViolata as e:
            sys.exit(f"Riga {n}: {e.messaggio}. Non è stato salvato nulla.")

        b = db.execute("SELECT id FROM biblioteche WHERE nome = ?", (nome_bib,)).fetchone()
        if b:
            bid = b["id"]
        else:
            bid = db.execute(
                "INSERT INTO biblioteche (nome, indirizzo, apertura, chiusura) VALUES (?, ?, ?, ?)",
                (nome_bib, ind, ap, ch),
            ).lastrowid
            nuove_bib += 1

        A._collega_dipartimenti(db, bid, dips, sostituisci=False)

        if not db.execute("SELECT 1 FROM spazi WHERE biblioteca_id = ? AND codice = ?", (bid, spazio[0])).fetchone():
            db.execute(
                "INSERT INTO spazi (biblioteca_id, codice, tipo, capienza, pos_x, pos_y, qr_token)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (bid, *spazio, secrets.token_urlsafe(12)),
            )
            nuovi_spazi += 1
    db.execute("COMMIT")
except Exception:
    db.execute("ROLLBACK")
    raise
finally:
    db.close()

print(f"Fatto: {nuove_bib} biblioteche nuove, {nuovi_spazi} spazi nuovi.")