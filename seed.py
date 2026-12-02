"""Dati di esempio per provare l'app. Si lancia una volta: python seed.py"""
import secrets
import sqlite3

import app as A

A.init_db()
db = sqlite3.connect(A.DB_PATH, isolation_level=None)
db.row_factory = sqlite3.Row
db.execute("PRAGMA foreign_keys = ON")

if db.execute("SELECT COUNT(*) FROM biblioteche").fetchone()[0]:
    print("Il database contiene già dei dati: niente da fare.")
else:
    db.execute("BEGIN IMMEDIATE")
    try:
        b1 = db.execute(
            "INSERT INTO biblioteche (nome, indirizzo, apertura, chiusura) VALUES ('Biblioteca Scientifica', 'Via Esempio 1', '08:00', '22:00')"
        ).lastrowid
        b2 = db.execute(
            "INSERT INTO biblioteche (nome, indirizzo, apertura, chiusura) VALUES ('Biblioteca Umanistica', 'Via Esempio 2', '09:00', '20:00')"
        ).lastrowid
        A._collega_dipartimenti(db, b1, ["Ingegneria"])
        A._collega_dipartimenti(db, b2, ["Lettere"])
        spazi = [  # biblioteca, codice, tipo, capienza, x, y
            (b1, "T1", "tavolo", 4, 0, 0), (b1, "T2", "tavolo", 6, 1, 0), (b1, "S1", "saletta", 8, 2, 0),
            (b2, "T1", "tavolo", 4, 0, 0), (b2, "T2", "tavolo", 6, 1, 0),
        ]
        for b, codice, tipo, cap, x, y in spazi:
            db.execute(
                "INSERT INTO spazi (biblioteca_id, codice, tipo, capienza, qr_token, pos_x, pos_y)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (b, codice, tipo, cap, secrets.token_urlsafe(12), x, y),
            )
        for email, nome, ruolo in [
            ("anna@studenti.example.it", "Anna", "studente"),
            ("marco@studenti.example.it", "Marco", "studente"),
            ("giulia@studenti.example.it", "Giulia", "studente"),
            ("admin@example.it", "Admin", "admin"),
        ]:
            db.execute("INSERT INTO utenti (email, nome, ruolo) VALUES (?, ?, ?)", (email, nome, ruolo))
        db.execute("COMMIT")
    except Exception:
        db.execute("ROLLBACK")
        raise
    print("Dati di esempio inseriti: 2 biblioteche, 5 spazi, 4 utenti.")
db.close()