"use strict";
const $ = (id) => document.getElementById(id);
const STATI = { attiva: "prenotata", in_corso: "in corso", conclusa: "conclusa", annullata: "annullata", scaduta: "scaduta" };
let biblioteche = [], spazioSel = null, utenteAttuale = null, tolleranzaMin = 15, prenotazioneNotificataId = null;

async function api(percorso, opzioni = {}) {
  const r = await fetch(percorso, { ...opzioni, headers: { "Content-Type": "application/json" } });
  const dati = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(dati.errore || "errore " + r.status);
  return dati;
}
function msg(testo, errore = false) { $("msg").textContent = testo; $("msg").className = errore ? "err" : "ok"; }
function mostra(vista) {
  for (const v of ["login", "prenota", "mie", "admin"]) $("v-" + v).hidden = v !== vista;
  $("nav").hidden = vista === "login";
  if (vista !== "prenota") chiudiQr();
  msg("");
}
function riempi(select, voci) {
  select.replaceChildren(...voci.map(([v, t]) => new Option(t, v)));
}
function intervallo() {
  return { inizio: `${$("giorno").value}T${$("dalle").value}`, fine: `${$("giorno").value}T${$("alle").value}` };
}
function tuttiDipartimenti() {
  return [...new Set(biblioteche.flatMap((b) => b.dipartimenti || (b.dipartimento ? [b.dipartimento] : [])))].sort();
}
function haDipartimento(b, dip) {
  return (b.dipartimenti || []).includes(dip) || b.dipartimento === dip;
}
function estraiIdBibliotecaDaQr(raw) {
  const s = (raw || "").trim();
  if (!s) return "";
  if (/^\d+$/.test(s)) return s;
  try {
    const u = new URL(s);
    const b = u.searchParams.get("bib");
    if (b && /^\d+$/.test(b.trim())) return b.trim();
  } catch {}
  const m = s.match(/[?&]bib=(\d+)/);
  return m ? m[1] : "";
}

function aggiornaRiepilogoSpazio() {
  if (!spazioSel) { $("conferma").hidden = true; return; }
  const maxDisp = Math.max(1, spazioSel.posti_liberi_intervallo ?? spazioSel.posti_liberi);
  $("posti-richiesti").max = String(maxDisp);
  let p = parseInt($("posti-richiesti").value, 10) || 1;
  if (p < 1) p = 1;
  if (p > maxDisp) p = maxDisp;
  $("posti-richiesti").value = String(p);
  const { inizio, fine } = intervallo();
  const etichetta = spazioSel.tipo === "saletta" ? `Saletta ${spazioSel.codice}` : `Tavolo ${spazioSel.codice}`;
  const mod = p > 1 || spazioSel.tipo === "saletta" ? `gruppo (${p} posti)` : "1 posto";
  $("riepilogo").textContent = `${etichetta} · ${mod} · ${inizio.replace("T", " ")} - ${fine.slice(11)}`;
  $("conferma").hidden = false;
}

async function entra(me) {
  utenteAttuale = me;
  const isAdmin = me.ruolo === "admin";
  biblioteche = await api("/api/biblioteche");
  $("chi").textContent = `${me.nome} (${isAdmin ? "admin" : "studente"})`;
  document.querySelector('[data-vista="prenota"]').hidden = isAdmin;
  document.querySelector('[data-vista="mie"]').hidden = isAdmin;
  document.querySelector('[data-vista="admin"]').hidden = !isAdmin;

  if (isAdmin) {
    $("checkin-popup").hidden = true;
    mostra("admin");
    await adminCarica();
    return;
  }

  filtriDip();
  const ora = new Date(Date.now() + 3600000);
  $("giorno").value = ora.toLocaleDateString("sv-SE");
  $("dalle").value = ora.toTimeString().slice(0, 2) + ":00";
  $("alle").value = String((ora.getHours() + 1) % 24).padStart(2, "0") + ":00";
  cambiaDip();
  mostra("prenota");
  await controllaCheckin();

  const bibUrl = new URLSearchParams(window.location.search).get("bib");
  if (bibUrl) {
    history.replaceState(null, "", "/");
    await applicaQrBiblioteca(bibUrl);
  }
}
function cambiaDip() {
  riempi($("bib"), biblioteche.filter((b) => haDipartimento(b, $("dip").value)).map((b) => [b.id, b.nome]));
  cerca();
}

let flusso = null, flussoBib = null;
function ascolta(bid) {
  if (flussoBib === bid) return;
  if (flusso) flusso.close();
  flussoBib = bid; flusso = new EventSource(`/api/biblioteche/${bid}/eventi`);
  flusso.onopen = () => { $("live").textContent = "Aggiornamento automatico attivo"; };
  flusso.onerror = () => { $("live").textContent = "Connessione persa, riprovo..."; };
  flusso.onmessage = () => {
    if (!$("v-prenota").hidden) cerca();
    if (utenteAttuale && utenteAttuale.ruolo !== "admin") controllaCheckin();
  };
}

async function cerca() {
  const idTarget = spazioSel && spazioSel.id;
  let riselezione = null;
  spazioSel = null; $("conferma").hidden = true;
  const b = biblioteche.find((x) => String(x.id) === $("bib").value);
  if (!b) return;
  $("orari").textContent = `Aperta dalle ${b.apertura} alle ${b.chiusura}`;
  const { inizio, fine } = intervallo();
  const spazi = await api(`/api/biblioteche/${b.id}/spazi?inizio=${inizio}&fine=${fine}`);
  ascolta(b.id);
  $("mappa").replaceChildren(...spazi.map((s) => {
    const liberi = s.posti_liberi_intervallo ?? s.posti_liberi, saletta = s.tipo === "saletta";
    const t = document.createElement("button");
    t.className = "tavolo " + (liberi === 0 ? "pieno" : liberi < s.capienza ? "parziale" : "libero");
    t.style.gridColumn = s.pos_x + 1; t.style.gridRow = s.pos_y + 1;
    t.textContent = `${saletta ? "Saletta" : "Tavolo"} ${s.codice}\n${liberi}/${s.capienza} liberi` + (saletta ? "\ngruppo" : "");
    t.disabled = liberi === 0;
    t.onclick = () => {
      spazioSel = { ...s, posti_liberi_intervallo: liberi };
      $("posti-richiesti").value = saletta ? String(Math.min(liberi, s.capienza)) : "1";
      document.querySelectorAll(".tavolo").forEach((x) => x.classList.toggle("scelto", x === t));
      aggiornaRiepilogoSpazio();
    };
    if (s.id === idTarget && !t.disabled) riselezione = t;
    return t;
  }));
  if (riselezione) riselezione.click();
}

// ---- Scansione QR code unico della biblioteca (fotocamera + inserimento manuale)
let streamQr = null, timerQr = null;
const canvasQr = document.createElement("canvas");
const ctxQr = canvasQr.getContext("2d", { willReadFrequently: true });

function chiudiQr() {
  if (timerQr) { clearInterval(timerQr); timerQr = null; }
  if (streamQr) { streamQr.getTracks().forEach((tr) => tr.stop()); streamQr = null; }
  $("qr-video").hidden = true;
  $("qr-box").hidden = true;
}

async function applicaQrBiblioteca(raw) {
  const bid = estraiIdBibliotecaDaQr(raw);
  const bib = biblioteche.find((x) => String(x.id) === String(bid));
  if (!bib) {
    msg("QR code della biblioteca non riconosciuto.", true);
    return;
  }
  const dip = (bib.dipartimenti && bib.dipartimenti[0]) || bib.dipartimento;
  if (dip && haDipartimento(bib, dip)) $("dip").value = dip;
  riempi($("bib"), biblioteche.filter((x) => haDipartimento(x, $("dip").value)).map((x) => [x.id, x.nome]));
  $("bib").value = String(bib.id);

  const adesso = new Date();
  const fineAdesso = new Date(adesso.getTime() + 3600000);
  $("giorno").value = adesso.toLocaleDateString("sv-SE");
  $("dalle").value = adesso.toTimeString().slice(0, 5);
  $("alle").value = fineAdesso.toTimeString().slice(0, 5);
  chiudiQr();
  await cerca();
  msg(`Biblioteca aperta: ${bib.nome}. Seleziona sulla mappa il tavolo o la saletta in cui vuoi andare.`);
}

async function apriQr() {
  $("qr-box").hidden = false;
  $("qr-input").value = "";
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || typeof jsQR !== "function") {
    $("qr-stato").textContent = "Fotocamera non disponibile qui: incolla o scrivi il link o l'ID della biblioteca qui sotto.";
    return;
  }
  try {
    streamQr = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" } });
    const vid = $("qr-video");
    vid.srcObject = streamQr;
    vid.hidden = false;
    await vid.play();
    $("qr-stato").textContent = "Inquadra il QR code della biblioteca con la fotocamera...";
    timerQr = setInterval(() => {
      if (vid.readyState !== vid.HAVE_ENOUGH_DATA) return;
      canvasQr.width = vid.videoWidth;
      canvasQr.height = vid.videoHeight;
      ctxQr.drawImage(vid, 0, 0, canvasQr.width, canvasQr.height);
      const img = ctxQr.getImageData(0, 0, canvasQr.width, canvasQr.height);
      const code = jsQR(img.data, img.width, img.height);
      if (code && code.data) {
        applicaQrBiblioteca(code.data);
      }
    }, 300);
  } catch {
    $("qr-stato").textContent = "Permesso fotocamera non concesso o non disponibile: puoi inserire il link o l'ID biblioteca a mano.";
  }
}

async function prenota() {
  try {
    const posti = parseInt($("posti-richiesti").value, 10) || 1;
    await api("/api/prenotazioni", {
      method: "POST",
      body: JSON.stringify({ spazio_id: spazioSel.id, posti, ...intervallo() }),
    });
    msg(posti > 1 ? `Prenotazione di gruppo (${posti} posti) effettuata.` : "Prenotazione effettuata.");
    await cerca();
  } catch (e) { msg(e.message, true); }
}

async function eseguiCheckin(pid) {
  try {
    await api(`/api/prenotazioni/${pid}/checkin`, { method: "POST" });
    prenotazioneNotificataId = null;
    $("checkin-popup").hidden = true;
    msg("Check-in confermato: prenotazione ora in corso.");
    if (!$("v-mie").hidden) await mie();
    if (!$("v-prenota").hidden) await cerca();
  } catch (e) {
    msg(e.message, true);
    await controllaCheckin();
    if (!$("v-mie").hidden) await mie();
  }
}

async function controllaCheckin() {
  if (!utenteAttuale || utenteAttuale.ruolo === "admin") {
    $("checkin-popup").hidden = true;
    return;
  }
  try {
    const lista = await api("/api/prenotazioni/mie");
    const ora = new Date();
    const daConfermare = lista.find((p) => {
      if (p.stato !== "attiva") return false;
      const inizioDt = new Date(p.inizio);
      const scadenzaDt = new Date(inizioDt.getTime() + tolleranzaMin * 60000);
      return ora >= inizioDt && ora <= scadenzaDt;
    });
    if (!daConfermare) {
      $("checkin-popup").hidden = true;
      return;
    }
    const inizioDt = new Date(daConfermare.inizio);
    const minutiTrascorsi = Math.max(0, Math.floor((ora - inizioDt) / 60000));
    const minutiResidui = Math.max(0, tolleranzaMin - minutiTrascorsi);
    prenotazioneNotificataId = daConfermare.id;
    $("checkin-testo").textContent =
      `La tua prenotazione per ${daConfermare.biblioteca_nome} · ${daConfermare.spazio_codice} (${daConfermare.inizio.replace("T", " ")}) è iniziata da ${minutiTrascorsi} min. Conferma entro ${minutiResidui} min o passerà a scaduta liberando il posto.`;
    $("checkin-popup").hidden = false;
  } catch {}
}

async function mie() {
  const lista = await api("/api/prenotazioni/mie");
  const ora = new Date();
  $("lista").replaceChildren(...(lista.length ? lista : [null]).map((p) => {
    const li = document.createElement("li"), testo = document.createElement("span");
    if (!p) { testo.textContent = "Nessuna prenotazione."; li.append(testo); return li; }
    const etichettaSpazio = p.spazio_tipo === "saletta" ? `Saletta ${p.spazio_codice}` : `Tavolo ${p.spazio_codice}`;
    const infoGruppo = p.tipo === "gruppo" ? ` · gruppo (${p.posti} posti)` : "";
    testo.textContent = `${p.biblioteca_nome} · ${etichettaSpazio}${infoGruppo} · ${p.inizio.replace("T", " ")} - ${p.fine.slice(11)} · ${STATI[p.stato]}`;
    li.append(testo);

    const az = document.createElement("div");
    az.className = "azioni-pren";

    const inizioDt = new Date(p.inizio);
    const scadenzaDt = new Date(inizioDt.getTime() + tolleranzaMin * 60000);
    if (p.stato === "attiva" && ora >= inizioDt && ora <= scadenzaDt) {
      const ci = document.createElement("button");
      ci.type = "button";
      ci.textContent = "Conferma check-in";
      ci.onclick = () => eseguiCheckin(p.id);
      az.append(ci);
    }

    if (p.stato === "attiva") {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "sec";
      b.textContent = "Annulla";
      b.onclick = async () => {
        try {
          await api(`/api/prenotazioni/${p.id}`, { method: "DELETE" });
          msg("Prenotazione annullata.");
          await mie();
          await controllaCheckin();
        } catch (e) { msg(e.message, true); }
      };
      az.append(b);
    }
    if (az.childElementCount) li.append(az);
    return li;
  }));
}

async function avvia() {
  const conf = await api("/api/config");
  if (typeof conf.tolleranza_checkin_minuti === "number") tolleranzaMin = conf.tolleranza_checkin_minuti;
  $("g-login").hidden = !conf.google; $("prova").hidden = !conf.prova;
  if (conf.prova) {
    const utenti = await api("/api/utenti");
    riempi($("utente"), utenti.map((u) => [u.id, u.nome + (u.ruolo === "admin" ? " (admin)" : "")]));
  }
  let me;
  try { me = await api("/api/me"); } catch { return mostra("login"); }
  entra(me);
}

$("entra").onclick = async () => { await api("/api/login-prova", { method: "POST", body: JSON.stringify({ utente_id: $("utente").value }) }); avvia(); };
$("esci").onclick = async () => {
  if (flusso) { flusso.close(); flusso = null; flussoBib = null; }
  utenteAttuale = null;
  prenotazioneNotificataId = null;
  $("checkin-popup").hidden = true;
  await api("/api/logout", { method: "POST" });
  avvia();
};
$("dip").onchange = cambiaDip; $("bib").onchange = cerca; $("cerca").onclick = cerca; $("prenota").onclick = prenota;
$("posti-richiesti").oninput = aggiornaRiepilogoSpazio;
$("checkin-conferma").onclick = () => { if (prenotazioneNotificataId) eseguiCheckin(prenotazioneNotificataId); };
$("checkin-chiudi").onclick = () => { $("checkin-popup").hidden = true; };
$("qr-apri").onclick = apriQr;
$("qr-chiudi").onclick = chiudiQr;
$("qr-usa").onclick = () => applicaQrBiblioteca($("qr-input").value);
document.querySelectorAll("[data-vista]").forEach((b) => b.onclick = () => {
  const v = b.dataset.vista;
  if (utenteAttuale && utenteAttuale.ruolo === "admin" && v !== "admin") return;
  mostra(v);
  if (v === "mie") { mie(); controllaCheckin(); }
  else if (v === "admin") adminCarica();
  else {
    controllaCheckin();
    if (bibModificate) { bibModificate = false; filtriDip(); cambiaDip(); } else cerca();
  }
});

setInterval(() => {
  if (utenteAttuale && utenteAttuale.ruolo !== "admin") {
    controllaCheckin();
    if (!$("v-mie").hidden) mie();
    if (!$("v-prenota").hidden) cerca();
  }
}, 20000);

// ---- Gestione (solo admin)
let bibAdmin = null, spazioAdmin = null, bibModificate = false;
const val = (id) => $(id).value.trim();
function filtriDip() {
  const prec = $("dip").value;
  const dips = tuttiDipartimenti();
  riempi($("dip"), dips.map((d) => [d, d]));
  if (prec && dips.includes(prec)) $("dip").value = prec;
}
async function adminCarica(scegli) {
  biblioteche = await api("/api/biblioteche"); bibModificate = true;
  riempi($("a-bib"), [["", "(nuova biblioteca)"], ...biblioteche.map((b) => [b.id, `${b.nome} · ${(b.dipartimenti || []).join(", ")}`])]);
  const bibFiltroPrec = $("ap-bib").value;
  riempi($("ap-bib"), [["", "Tutte le biblioteche"], ...biblioteche.map((b) => [b.id, b.nome])]);
  if (bibFiltroPrec && biblioteche.some((b) => String(b.id) === bibFiltroPrec)) $("ap-bib").value = bibFiltroPrec;
  $("a-bib").value = scegli ?? "";
  adminBib();
  await adminPrenotazioni();
}
function adminBib() {
  bibAdmin = $("a-bib").value || null;
  const b = biblioteche.find((x) => String(x.id) === bibAdmin) || { nome: "", dipartimenti: [], indirizzo: "", apertura: "08:00", chiusura: "22:00" };
  $("a-nome").value = b.nome;
  $("a-dip").value = (b.dipartimenti || []).join(" | ");
  $("a-ind").value = b.indirizzo || "";
  $("a-ap").value = b.apertura; $("a-ch").value = b.chiusura;
  $("a-elimina-bib").hidden = $("a-spazi-box").hidden = !bibAdmin;
  if (bibAdmin) {
    renderQrBiblioteca(b);
    adminSpazi();
  } else {
    $("a-bib-qr").replaceChildren();
  }
}
function renderQrBiblioteca(b) {
  const box = $("a-bib-qr");
  box.replaceChildren();
  const link = `${window.location.origin}/?bib=${encodeURIComponent(b.id)}`;

  const riga = document.createElement("div");
  riga.className = "qr-manuale";

  const qrWrap = document.createElement("div");
  if (typeof QRCode === "function") {
    new QRCode(qrWrap, { text: link, width: 120, height: 120 });
  } else {
    qrWrap.textContent = "Libreria QR non caricata";
  }

  const info = document.createElement("div");
  const titolo = document.createElement("strong");
  titolo.textContent = b.nome;
  const linkBox = document.createElement("div");
  linkBox.className = "qr-code-box";
  linkBox.textContent = link;

  const scarica = document.createElement("button");
  scarica.type = "button";
  scarica.className = "chiaro";
  scarica.textContent = "Scarica QR biblioteca (PNG)";
  scarica.onclick = () => {
    const canvas = qrWrap.querySelector("canvas");
    const img = qrWrap.querySelector("img");
    const href = canvas ? canvas.toDataURL("image/png") : (img ? img.src : "");
    if (!href) { msg("Impossibile esportare l'immagine QR.", true); return; }
    const a = document.createElement("a");
    a.href = href;
    a.download = `qr-biblioteca-${b.id}.png`;
    a.click();
  };

  info.append(titolo, linkBox);
  riga.append(qrWrap, info, scarica);
  box.append(riga);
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
async function adminPrenotazioni() {
  const qs = new URLSearchParams();
  if ($("ap-bib").value) qs.set("biblioteca_id", $("ap-bib").value);
  if ($("ap-stato").value) qs.set("stato", $("ap-stato").value);
  const lista = await api(`/api/admin/prenotazioni${qs.toString() ? "?" + qs.toString() : ""}`);
  const cont = $("a-prenotazioni");
  if (!cont) return;
  cont.replaceChildren(...(lista.length ? lista : [null]).map((p) => {
    const li = document.createElement("li");
    if (!p) {
      li.textContent = "Nessuna prenotazione trovata con i filtri selezionati.";
      return li;
    }
    const gruppo = p.tipo === "gruppo" ? ` · gruppo (${p.posti} posti)` : "";
    const span = document.createElement("span");
    span.textContent = `${p.biblioteca_nome} · ${p.spazio_tipo === "saletta" ? "Saletta" : "Tavolo"} ${p.spazio_codice}${gruppo} · ${p.organizzatore_nome} (${p.organizzatore_email}) · ${p.inizio.replace("T", " ")} - ${p.fine.slice(11)} · ${STATI[p.stato] || p.stato}`;
    li.append(span);
    return li;
  }));
}
async function azione(f) { try { await f(); } catch (e) { msg(e.message, true); } }
$("a-bib").onchange = adminBib;
$("ap-bib").onchange = () => azione(adminPrenotazioni);
$("ap-stato").onchange = () => azione(adminPrenotazioni);
$("ap-aggiorna").onclick = () => azione(adminPrenotazioni);
$("a-salva-bib").onclick = () => azione(async () => {
  const dips = val("a-dip").split("|").map((x) => x.trim()).filter(Boolean);
  const corpo = JSON.stringify({ nome: val("a-nome"), dipartimenti: dips, indirizzo: val("a-ind"), apertura: $("a-ap").value, chiusura: $("a-ch").value });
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