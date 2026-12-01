"use strict";
// Frontend in JavaScript puro. I dati del server si inseriscono SEMPRE con textContent
// (mai innerHTML): così un nome o un testo malevolo non può eseguire codice (XSS).
const $ = (id) => document.getElementById(id);
const STATI = { attiva: "prenotata", in_corso: "in corso", conclusa: "conclusa", annullata: "annullata", scaduta: "scaduta" };
let biblioteche = [], spazioSel = null;

async function api(percorso, opzioni = {}) {
  const r = await fetch(percorso, { ...opzioni,
    headers: { "Content-Type": "application/json" } });   // l'identità sta nel cookie di sessione
  const dati = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(dati.errore || "errore " + r.status);
  return dati;
}
function msg(testo, errore = false) { $("msg").textContent = testo; $("msg").className = errore ? "err" : "ok"; }
function mostra(vista) {
  for (const v of ["login", "prenota", "mie", "admin"]) $("v-" + v).hidden = v !== vista;
  $("nav").hidden = vista === "login"; msg("");
}
function riempi(select, voci) {  // voci: [[valore, testo], ...]
  select.replaceChildren(...voci.map(([v, t]) => new Option(t, v)));
}
function intervallo() {
  return { inizio: `${$("giorno").value}T${$("dalle").value}`, fine: `${$("giorno").value}T${$("alle").value}` };
}

async function entra(me) {
  biblioteche = await api("/api/biblioteche");
  $("chi").textContent = me.nome;
  document.querySelector('[data-vista="admin"]').hidden = me.ruolo !== "admin";
  riempi($("dip"), [...new Set(biblioteche.map((b) => b.dipartimento))].sort().map((d) => [d, d]));
  const ora = new Date(Date.now() + 3600000);   // proposta: tra un'ora, per un'ora
  $("giorno").value = ora.toLocaleDateString("sv-SE");
  $("dalle").value = ora.toTimeString().slice(0, 2) + ":00";
  $("alle").value = String((ora.getHours() + 1) % 24).padStart(2, "0") + ":00";
  cambiaDip(); mostra("prenota");
}
function cambiaDip() {
  riempi($("bib"), biblioteche.filter((b) => b.dipartimento === $("dip").value).map((b) => [b.id, b.nome]));
  cerca();
}
// Tempo reale: un solo EventSource, sulla biblioteca che si sta guardando.
// Il server non invia i dati, ma solo «è cambiato qualcosa»: il browser rilegge l'elenco.
let flusso = null, flussoBib = null;
function ascolta(bid) {
  if (flussoBib === bid) return;
  if (flusso) flusso.close();
  flussoBib = bid; flusso = new EventSource(`/api/biblioteche/${bid}/eventi`);
  flusso.onopen = () => { $("live").textContent = "Aggiornamento automatico attivo"; };
  flusso.onerror = () => { $("live").textContent = "Connessione persa, riprovo..."; };
  flusso.onmessage = () => { if (!$("v-prenota").hidden) cerca(); };
}
async function cerca() {
  const idSel = spazioSel && spazioSel.id; let riselezione = null;   // mantiene il tavolo scelto
  spazioSel = null; $("conferma").hidden = true;
  const b = biblioteche.find((x) => String(x.id) === $("bib").value);
  if (!b) return;
  $("orari").textContent = `Aperta dalle ${b.apertura} alle ${b.chiusura}`;
  const { inizio, fine } = intervallo();
  const spazi = await api(`/api/biblioteche/${b.id}/spazi?inizio=${inizio}&fine=${fine}`);
  ascolta(b.id);
  $("mappa").replaceChildren(...spazi.map((s) => {
    const liberi = s.posti_liberi_intervallo ?? s.posti_liberi, gruppi = s.tipo === "saletta";
    const t = document.createElement("button");
    t.className = "tavolo " + (liberi === 0 ? "pieno" : liberi < s.capienza ? "parziale" : "libero");
    t.style.gridColumn = s.pos_x + 1; t.style.gridRow = s.pos_y + 1;   // posizione nello schema
    t.textContent = `${gruppi ? "Saletta" : "Tavolo"} ${s.codice}\n${liberi}/${s.capienza} liberi` + (gruppi ? "\nsolo gruppi" : "");
    t.disabled = liberi === 0 || gruppi;
    t.onclick = () => {
      spazioSel = s;
      document.querySelectorAll(".tavolo").forEach((x) => x.classList.toggle("scelto", x === t));
      $("riepilogo").textContent = `Tavolo ${s.codice}, ${inizio.replace("T", " ")} - ${fine.slice(11)}`;
      $("conferma").hidden = false;
    };
    if (s.id === idSel && !t.disabled) riselezione = t;
    return t;
  }));
  if (riselezione) riselezione.click();
}
async function prenota() {
  try {
    await api("/api/prenotazioni", { method: "POST", body: JSON.stringify({ spazio_id: spazioSel.id, ...intervallo() }) });
    msg("Prenotazione effettuata."); await cerca();
  } catch (e) { msg(e.message, true); }
}
async function mie() {
  const lista = await api("/api/prenotazioni/mie");
  $("lista").replaceChildren(...(lista.length ? lista : [null]).map((p) => {
    const li = document.createElement("li"), testo = document.createElement("span");
    if (!p) { testo.textContent = "Nessuna prenotazione."; li.append(testo); return li; }
    testo.textContent = `${p.biblioteca_nome} · ${p.spazio_codice} · ${p.inizio.replace("T", " ")} - ${p.fine.slice(11)} · ${STATI[p.stato]}`;
    li.append(testo);
    if (p.stato === "attiva") {
      const b = document.createElement("button"); b.textContent = "Annulla";
      b.onclick = async () => { try { await api(`/api/prenotazioni/${p.id}`, { method: "DELETE" }); msg("Prenotazione annullata."); mie(); }
                                catch (e) { msg(e.message, true); } };
      li.append(b);
    }
    return li;
  }));
}
async function avvia() {
  const conf = await api("/api/config");
  $("g-login").hidden = !conf.google; $("prova").hidden = !conf.prova;
  if (conf.prova) {
    const utenti = await api("/api/utenti");
    riempi($("utente"), utenti.map((u) => [u.id, u.nome + (u.ruolo === "admin" ? " (admin)" : "")]));
  }
  let me;
  try { me = await api("/api/me"); } catch { return mostra("login"); }   // 401: non autenticato
  entra(me);
}

$("entra").onclick = async () => { await api("/api/login-prova", { method: "POST", body: JSON.stringify({ utente_id: $("utente").value }) }); avvia(); };
$("esci").onclick = async () => { if (flusso) { flusso.close(); flusso = null; flussoBib = null; }
  await api("/api/logout", { method: "POST" }); avvia(); };
$("dip").onchange = cambiaDip; $("bib").onchange = cerca; $("cerca").onclick = cerca; $("prenota").onclick = prenota;
document.querySelectorAll("[data-vista]").forEach((b) => b.onclick = () => {
  const v = b.dataset.vista; mostra(v);
  if (v === "mie") mie();
  else if (v === "admin") adminCarica();
  else if (bibModificate) { bibModificate = false; filtriDip(); cambiaDip(); } else cerca(); });

// ---- Gestione (solo admin). Il server controlla comunque il ruolo ad ogni richiesta.
let bibAdmin = null, spazioAdmin = null, bibModificate = false;
const val = (id) => $(id).value.trim();
function filtriDip() {
  const prec = $("dip").value;
  riempi($("dip"), [...new Set(biblioteche.map((b) => b.dipartimento))].sort().map((d) => [d, d]));
  if (prec) $("dip").value = prec;
}
async function adminCarica(scegli) {
  biblioteche = await api("/api/biblioteche"); bibModificate = true;
  riempi($("a-bib"), [["", "(nuova biblioteca)"], ...biblioteche.map((b) => [b.id, `${b.nome} - ${b.dipartimento}`])]);
  $("a-bib").value = scegli ?? "";
  adminBib();
}
function adminBib() {
  bibAdmin = $("a-bib").value || null;
  const b = biblioteche.find((x) => String(x.id) === bibAdmin) || { nome: "", dipartimento: "", indirizzo: "", apertura: "08:00", chiusura: "22:00" };
  $("a-nome").value = b.nome; $("a-dip").value = b.dipartimento; $("a-ind").value = b.indirizzo || "";
  $("a-ap").value = b.apertura; $("a-ch").value = b.chiusura;
  $("a-elimina-bib").hidden = $("a-spazi-box").hidden = !bibAdmin;
  if (bibAdmin) adminSpazi();
}
function spazioForm(s) {
  spazioAdmin = s ? s.id : null;
  $("s-cod").value = s ? s.codice : ""; $("s-tipo").value = s ? s.tipo : "tavolo"; $("s-cap").value = s ? s.capienza : "";
  $("s-x").value = s && s.pos_x !== null ? s.pos_x : ""; $("s-y").value = s && s.pos_y !== null ? s.pos_y : "";
}
async function adminSpazi() {
  const spazi = await api(`/api/biblioteche/${bibAdmin}/spazi`);
  $("a-spazi").replaceChildren(...spazi.map((s) => {
    const li = document.createElement("li"), testo = document.createElement("span"), az = document.createElement("div");
    testo.textContent = `${s.tipo === "saletta" ? "Saletta" : "Tavolo"} ${s.codice}, ${s.capienza} posti`;
    const mod = document.createElement("button"), del = document.createElement("button");
    mod.textContent = "Modifica"; mod.onclick = () => spazioForm(s);
    del.textContent = "Elimina"; del.className = "sec";
    del.onclick = () => azione(async () => { if (confirm(`Eliminare ${s.codice}?`)) { await api(`/api/spazi/${s.id}`, { method: "DELETE" }); adminSpazi(); } });
    az.append(mod, del); li.append(testo, az); return li;
  }));
  spazioForm(null);
}
async function azione(f) { try { await f(); } catch (e) { msg(e.message, true); } }
$("a-bib").onchange = adminBib;
$("a-salva-bib").onclick = () => azione(async () => {
  const corpo = JSON.stringify({ nome: val("a-nome"), dipartimento: val("a-dip"), indirizzo: val("a-ind"), apertura: $("a-ap").value, chiusura: $("a-ch").value });
  const r = await api(bibAdmin ? `/api/biblioteche/${bibAdmin}` : "/api/biblioteche", { method: bibAdmin ? "PUT" : "POST", body: corpo });
  await adminCarica(bibAdmin || r.id); msg("Biblioteca salvata.");
});
$("a-elimina-bib").onclick = () => azione(async () => {
  if (!confirm("Eliminare la biblioteca e tutti i suoi spazi?")) return;
  await api(`/api/biblioteche/${bibAdmin}`, { method: "DELETE" }); await adminCarica(); msg("Biblioteca eliminata.");
});
$("s-nuovo").onclick = () => spazioForm(null);
$("s-salva").onclick = () => azione(async () => {
  const corpo = JSON.stringify({ biblioteca_id: Number(bibAdmin), codice: val("s-cod"), tipo: $("s-tipo").value, capienza: val("s-cap"), pos_x: val("s-x"), pos_y: val("s-y") });
  await api(spazioAdmin ? `/api/spazi/${spazioAdmin}` : "/api/spazi", { method: spazioAdmin ? "PUT" : "POST", body: corpo });
  msg("Spazio salvato."); adminSpazi();
});
$("csv-invia").onclick = () => azione(async () => {
  const f = $("csv").files[0]; if (!f) { msg("Scegli prima un file CSV.", true); return; }
  const r = await api("/api/admin/import", { method: "POST", body: JSON.stringify({ csv: await f.text() }) });
  $("csv-esito").textContent = `Biblioteche nuove: ${r.biblioteche_nuove}\nSpazi nuovi: ${r.spazi_nuovi}\nSpazi già presenti: ${r.spazi_gia_presenti}`;
  msg("Importazione completata."); adminCarica();
});
avvia();