# Studio Spot — Prenotazione di spazi studio nelle biblioteche UniMoRe

Applicazione web per la ricerca e la prenotazione di tavoli e salette studio nelle biblioteche dell'Università degli Studi di Modena e Reggio Emilia (UniMoRe), con mappa degli spazi, prenotazioni singole e di gruppo, check-in di presenza con scadenza automatica, QR code di biblioteca e pannello amministrativo.

- **Studente:** Chiara Meschieri
- **Corso / A.A.:** Tecnologie Web — A.A. 2026–2027
- **Repository:** https://github.com/350183-tech/tesina-tecnologie-web

## Presentazione

Puoi aprire la presentazione di **Studio Spot** direttamente da qui:
- **PDF della presentazione :** [Apri Studio Spot.pdf](https://canva.link/chk0o8dursegt99)


## Funzionalità principali

- Filtro per dipartimento, biblioteca, giorno e fascia oraria.
- Mappa a griglia degli spazi (`tavolo` e `saletta`) con calcolo dei posti liberi minimi nell'intervallo selezionato e indicatori visivi di disponibilità.
- Prenotazioni singole e di gruppo, annullamento e gestione degli stati (`attiva`, `in_corso`, `conclusa`, `annullata`, `scaduta`).
- Avviso di check-in in-app e scadenza automatica delle prenotazioni non confermate oltre la tolleranza impostata (`TOLLERANZA_CHECKIN_MINUTI`, 15 minuti di default).
- Generazione e scaricamento del QR code unico per biblioteca per aprire subito la mappa degli spazi.
- Area amministrativa per creare, modificare o eliminare biblioteche, gestire spazi, importare dati da file e monitorare le prenotazioni.

## Architettura e scelte tecniche

- **Backend:** Python con Flask e SQLite (`sqlite3`) tramite SQL esplicito (senza ORM), per mantenere leggibili e verificabili query, vincoli e transazioni.
- **Integrità e concorrenza:** i controlli che dipendono dallo stato attuale del database (capienza minima nell'intervallo, limite giornaliero per utente, sovrapposizioni) vengono eseguiti all'interno di transazioni (`BEGIN IMMEDIATE`) con gestione centralizzata degli errori (`RegolaViolata` -> risposta JSON con codice HTTP e `ROLLBACK` in caso di violazione).
- **Frontend:** HTML, CSS e JavaScript puro serviti direttamente da Flask (niente configurazioni CORS aggiuntive né strumenti di build complessi), con griglia CSS per la piantina e inserimento dei dati tramite `textContent` per prevenire XSS.
- **Configurazione e accessi:** gestione di ruoli (`studente` / `admin`), QR code di biblioteca e parametri/segreti letti tramite variabili d'ambiente.

## Avvio in locale

1. Installa Flask e posizionati nella cartella del progetto.
2. Verifica o inizializza il database con lo schema e i dati di seed o importazione.
3. Avvia il server con `python app.py` e apri `http://127.0.0.1:5000` nel browser.

## Limiti noti e sviluppi futuri

- Il QR code velocizza l'apertura della mappa della biblioteca, ma non certifica da solo la presenza fisica.
- SQLite è adatto allo sviluppo e a carichi contenuti; per un'elevata concorrenza in produzione l'alternativa è un database come PostgreSQL.
- Possibili evoluzioni: login istituzionale OAuth2, notifiche push / PWA installabile e ulteriori affinamenti sulle regole di gruppo e prolungamento.

## Uso dell'intelligenza artificiale

*(Compila questa sezione indicando strumenti usati, attività svolte — ad esempio supporto su codice, query, test, documentazione e slide — e verifica finale da parte tua.)*
