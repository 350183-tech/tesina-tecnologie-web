PRAGMA foreign_keys = ON;

CREATE TABLE biblioteche (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    nome         TEXT NOT NULL,
    dipartimento TEXT NOT NULL,
    indirizzo    TEXT,
    lat          REAL,
    lng          REAL,
    apertura     TEXT NOT NULL DEFAULT '08:00',
    chiusura     TEXT NOT NULL DEFAULT '22:00'
);

CREATE TABLE spazi (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    biblioteca_id INTEGER NOT NULL REFERENCES biblioteche(id) ON DELETE CASCADE,
    codice        TEXT NOT NULL,
    tipo          TEXT NOT NULL CHECK (tipo IN ('tavolo', 'saletta')),
    capienza      INTEGER NOT NULL CHECK (capienza > 0),
    qr_token      TEXT NOT NULL UNIQUE,
    pos_x         INTEGER,
    pos_y         INTEGER,
    UNIQUE (biblioteca_id, codice)
);

CREATE TABLE utenti (
    id    INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    nome  TEXT NOT NULL,
    ruolo TEXT NOT NULL DEFAULT 'studente' CHECK (ruolo IN ('studente', 'admin'))
);

CREATE TABLE prenotazioni (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    spazio_id        INTEGER NOT NULL REFERENCES spazi(id) ON DELETE CASCADE,
    organizzatore_id INTEGER NOT NULL REFERENCES utenti(id),
    tipo             TEXT NOT NULL CHECK (tipo IN ('singola', 'gruppo')),
    posti            INTEGER NOT NULL CHECK (posti > 0),
    inizio           TEXT NOT NULL,
    fine             TEXT NOT NULL,
    stato            TEXT NOT NULL DEFAULT 'attiva'
                     CHECK (stato IN ('attiva', 'in_corso', 'conclusa', 'annullata', 'scaduta')),
    CHECK (fine > inizio)
);

CREATE TABLE partecipanti (
    prenotazione_id INTEGER NOT NULL REFERENCES prenotazioni(id) ON DELETE CASCADE,
    utente_id       INTEGER NOT NULL REFERENCES utenti(id),
    conferma        TEXT NOT NULL DEFAULT 'in_attesa'
                    CHECK (conferma IN ('in_attesa', 'presente', 'assente')),
    PRIMARY KEY (prenotazione_id, utente_id)
);

CREATE INDEX idx_pren_spazio_tempo ON prenotazioni (spazio_id, inizio, fine);
CREATE INDEX idx_part_utente ON partecipanti (utente_id);