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
  for (const v of ["login", "prenota", "mie"]) $("v-" + v).hidden = v !== vista;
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
async function cerca() {
  spazioSel = null; $("conferma").hidden = true;
  const b = biblioteche.find((x) => String(x.id) === $("bib").value);
  if (!b) return;
  $("orari").textContent = `Aperta dalle ${b.apertura} alle ${b.chiusura}`;
  const { inizio, fine } = intervallo();
  const spazi = await api(`/api/biblioteche/${b.id}/spazi?inizio=${inizio}&fine=${fine}`);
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
    return t;
  }));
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
$("esci").onclick = async () => { await api("/api/logout", { method: "POST" }); avvia(); };
$("dip").onchange = cambiaDip; $("bib").onchange = cerca; $("cerca").onclick = cerca; $("prenota").onclick = prenota;
document.querySelectorAll("[data-vista]").forEach((b) => b.onclick = () => {
  mostra(b.dataset.vista); if (b.dataset.vista === "mie") mie(); else cerca(); });
avvia();