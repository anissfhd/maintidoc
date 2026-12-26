// Conversation : question, réponse en flux, preuves et validation humaine.
import { api, el, icon, loadImage, request, richText } from "./lib.js";
import { openPage } from "./viewer.js";

const SAMPLES = [
  ["manuels", "Chercher dans les manuels", "Quelle est la pression maximale de ravitaillement de l'AV-8 moteur tournant ?"],
  ["manuels", "Trouver une procédure", "Quelles précautions prendre avant de nettoyer un avion à l'eau ?"],
  ["equipements", "Consulter un historique", "Historique de N611SK sur la corrosion"],
  ["tickets", "Préparer un ticket", "Crée un ticket pour N611SK : fuite hydraulique au train avant"],
];
const STATUS_NOTES = {
  a_verifier: "Certaines phrases n'ont pas de citation. Vérifiez-les dans le manuel.",
  abstention: "Aucune preuve suffisante : l'assistant préfère ne pas répondre.",
};

let thread = crypto.randomUUID().replaceAll("-", "");
let log = null, proof = null, picture = null, busy = false;

export function assistantView(user, refreshCount) {
  log = el("div", { class: "log-inner", role: "log", "aria-live": "polite" });
  proof = el("aside", { class: "proof", "aria-label": "Preuves" });
  emptyProof();
  const text = el("textarea", { name: "question", rows: 1, maxLength: 2000, placeholder: "Posez une question de maintenance", "aria-label": "Votre question" });
  const send = el("button", { class: "primary" }, "Envoyer");
  const file = el("input", { type: "file", accept: "image/jpeg,image/png,image/webp" });
  const fileLabel = el("span", {}, "Joindre une photo");
  const detach = el("button", { type: "button", class: "quiet", hidden: true, onclick: () => setPicture(null) }, "Retirer");

  function setPicture(value, name) {
    picture = value; detach.hidden = !value; file.value = "";
    fileLabel.textContent = value ? name : "Joindre une photo";
  }
  file.addEventListener("change", async () => {
    const chosen = file.files[0];
    if (!chosen) return;
    if (chosen.size > 6_000_000) { note("Photo trop volumineuse : 6 Mo au maximum."); return setPicture(null); }
    const data = await new Promise((done) => { const r = new FileReader(); r.onload = () => done(r.result); r.readAsDataURL(chosen); });
    setPicture(data, chosen.name);
  });

  async function submit(question) {
    if (busy || !question.trim()) return;
    busy = send.disabled = true;
    const image = picture;
    text.value = ""; text.style.height = ""; setPicture(null);
    log.querySelector(".samples")?.closest(".welcome")?.remove();
    await ask(question.trim(), image, user, refreshCount);
    busy = send.disabled = false;
    text.focus();
  }
  const form = el("form", { onsubmit: (e) => { e.preventDefault(); submit(text.value); } }, text,
    el("div", { class: "row" },
      el("div", { class: "row" }, el("label", { class: "attach" }, file, icon("photo"), fileLabel), detach),
      el("div", { class: "row" }, el("button", { type: "button", onclick: () => { if (!busy) reset(submit); } }, "Nouvelle conversation"), send)));
  text.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); form.requestSubmit(); } });
  text.addEventListener("input", () => { text.style.height = "auto"; text.style.height = `${text.scrollHeight + 2}px`; });

  const view = el("div", { class: "assistant" },
    el("section", { class: "talk", "aria-label": "Conversation" }, el("div", { class: "log" }, log), el("div", { class: "composer" }, form)), proof);
  reset(submit);
  return view;
}

function reset(submit) {
  thread = crypto.randomUUID().replaceAll("-", "");
  emptyProof();
  log.replaceChildren(el("div", { class: "welcome stack" },
    el("h1", {}, "Que faut-il vérifier ?"),
    el("p", { class: "muted" }, "Posez une question ou joignez une photo. Chaque réponse cite la page du manuel, et l'historique vient des rapports de la FAA."),
    el("div", { class: "samples" }, SAMPLES.map(([name, title, s]) => el("button", { type: "button", onclick: () => submit(s) }, icon(name), el("strong", {}, title), el("span", {}, s))))));
}

function emptyProof() {
  proof.classList.remove("filled");
  proof.replaceChildren();
}

const note = (text) => log.append(el("p", { class: "note warn" }, text));
const follow = () => log.lastElementChild?.scrollIntoView({ block: "end" });

async function ask(question, image, user, refreshCount) {
  log.append(el("div", { class: "said" }, image && el("img", { src: image, alt: "Photo jointe" }), question));
  const steps = el("ol", { class: "steps" });
  const body = el("div", { class: "reply-text" });
  const reply = el("article", { class: "reply" }, steps, body);
  log.append(reply); follow();
  const started = performance.now();
  const time = el("span", { class: "num", "aria-hidden": "true" });
  const advance = (label) => {
    steps.lastElementChild?.classList.remove("now");
    steps.append(el("li", { class: "now" }, label, time)); // le chronomètre suit l'étape en cours
  };
  advance("Envoi");
  const clock = setInterval(() => { time.textContent = `${Math.round((performance.now() - started) / 1000)} s`; }, 1000);
  try {
    const response = await request("/api/chat", { method: "POST", json: { question, thread_id: thread, image_b64: image ? image.split(",")[1] : "" } });
    for await (const event of events(response)) {
      if (event.type === "etape") advance(event.detail ? `${event.nom} (${event.detail})` : event.nom);
      if (event.type === "preuves") showProof(event.preuves, new Set());
      if (event.type === "erreur") throw new Error(event.texte);
      if (event.type === "reponse") clearInterval(clock);
      if (event.type === "reponse") finish(reply, body, steps, event, user, refreshCount, started);
      follow();
    }
  } catch (error) {
    steps.remove();
    reply.append(el("p", { class: "error" }, error.message));
  } finally { clearInterval(clock); }
  follow();
}

async function* events(response) {
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += value;
    const parts = buffer.split("\n\n");
    buffer = parts.pop();
    for (const part of parts) if (part.startsWith("data: ")) yield JSON.parse(part.slice(6));
  }
}

function finish(reply, body, steps, event, user, refreshCount, started) {
  const cited = new Set(event.verification?.cited ?? []);
  const cite = (n) => el("button", { type: "button", class: "cite", "aria-label": `Voir la preuve ${n}`, onclick: (e) => focusProof(n, e.currentTarget) }, String(n));
  body.replaceChildren(...richText(event.texte, event.preuves.length ? cite : null));
  const seconds = Math.max(1, Math.round((performance.now() - started) / 1000));
  const how = { genere: "Réponse rédigée par le modèle, citations contrôlées", extractif: "Extraits exacts, sans rédaction", donnees: "Données de maintenance", ticket: "Ticket à valider" }[event.mode];
  steps.querySelector(".num")?.remove();
  steps.lastElementChild?.classList.remove("now");
  const summary = [event.statut === "a_verifier" ? "Réponse rédigée par le modèle" : how, `${seconds} s`, `${steps.children.length} étapes`].filter(Boolean).join(", ");
  const trace = el("details", { class: "trace" }, el("summary", {}, summary), steps);
  if (event.verification?.original) {
    reply.append(el("details", { class: "original", open: true }, el("summary", {}, "Version anglaise contrôlée (fait foi)"),
      el("div", { lang: "en" }, richText(event.verification.original, cite))));
  }
  const removed = event.mode === "genere" ? event.verification?.retirees : 0;
  if (removed) reply.append(el("p", { class: "note" }, removed > 1 ? `${removed} phrases sans appui suffisant ont été retirées.` : "Une phrase sans appui suffisant a été retirée."));
  if (STATUS_NOTES[event.statut]) reply.append(el("p", { class: "note warn" }, STATUS_NOTES[event.statut]));
  if (event.validation) { reply.append(approvalCard(event.validation, user, refreshCount)); refreshCount(); }
  reply.append(trace);
  if (event.preuves.length) showProof(event.preuves, cited);
}

function showProof(list, cited) {
  proof.classList.add("filled");
  const sorted = [...list].sort((a, b) => cited.has(b.number) - cited.has(a.number) || a.number - b.number);
  proof.replaceChildren(el("h2", {}, "Preuves"), el("p", { class: "note" }, "Cliquez sur une page pour l'ouvrir en grand."), el("ol", {}, sorted.map((p) => {
    const img = el("img", { alt: `Page ${p.page} du manuel`, loading: "lazy" });
    const figure = p.figures?.[0];
    loadImage(img, figure ? `/api/figures/${figure.file}` : `/api/documents/${encodeURIComponent(p.doc_id)}/pages/${p.page}?dpi=70`).catch(() => img.closest("button")?.remove());
    return el("li", { id: `preuve-${p.number}`, class: cited.has(p.number) && "cited" },
      el("header", {}, el("span", { class: "rank" }, String(p.number)), el("h3", {}, p.title)),
      el("p", { class: "note" }, [`Page ${p.page}`, p.section, cited.has(p.number) ? "citée" : "consultée"].filter(Boolean).join(", ")),
      el("button", { type: "button", class: "facsimile", "aria-label": `Ouvrir la page ${p.page} en grand`, onclick: () => openPage(p.doc_id, p.title, p.page) }, img),
      figure && el("p", { class: "note" }, figure.caption),
      el("blockquote", { lang: "en", tabIndex: 0 }, p.text));
  })));
  proof.scrollTop = 0;
}

function focusProof(n, button) {
  document.querySelectorAll(".cite.on, .proof li.on").forEach((x) => x.classList.remove("on"));
  const item = document.getElementById(`preuve-${n}`);
  if (!item) return;
  item.classList.add("on"); button.classList.add("on");
  item.scrollIntoView({ block: "start", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
}

export function approvalCard({ id, draft, similar = [], error = "" }, user, refreshCount) {
  const title = el("input", { value: draft.title, maxLength: 140, required: true });
  const description = el("textarea", { value: draft.description, rows: 3, maxLength: 4000, required: true });
  const priority = el("select", {}, ["basse", "normale", "haute", "critique"].map((p) => el("option", { value: p, selected: p === draft.priority }, p)));
  const message = el("p", { class: "note warn", role: "status" }, error);
  const approve = el("button", { class: "approve" }, "Valider et créer le ticket");
  const reject = el("button", { type: "button", onclick: () => decide("rejeter") }, "Rejeter");
  const allowed = () => user.permissions.includes(priority.value === "critique" || draft.priority === "critique" ? "tickets:valider_critique" : "tickets:valider");
  const check = () => {
    approve.disabled = !allowed();
    if (!allowed()) message.textContent = "Priorité critique : un superviseur doit valider ce ticket. Il le trouvera dans Validations.";
    else if (!error) message.textContent = "";
  };
  const card = el("form", { class: "approval", onsubmit: (e) => { e.preventDefault(); decide("valider"); } },
    el("h3", {}, `Ticket à valider pour ${draft.equipment_id}`),
    el("div", { class: "fields" },
      el("label", {}, "Titre", title), el("label", {}, "Priorité", priority),
      el("label", { class: "wide" }, "Description", description)),
    similar.length > 0 && el("p", { class: "note" }, `Déjà ouvert(s) sur cet appareil : ${similar.map((t) => `${t.title} (${t.id})`).join(", ")}`),
    message, el("div", { class: "row" }, approve, reject));
  priority.addEventListener("change", check); check();

  async function decide(decision) {
    approve.disabled = reject.disabled = true;
    try {
      const result = await api(`/api/approvals/${id}`, { method: "POST", json: { decision, title: title.value, description: description.value, priority: priority.value } });
      if (result.validation) throw new Error(`Le ticket n'a pas été créé : ${result.validation.error} Réessayez.`);
      card.replaceWith(el("p", { class: "done", role: "status" }, result.texte));
    } catch (problem) { message.textContent = problem.message; reject.disabled = false; approve.disabled = !allowed(); }
    refreshCount();
  }
  return card;
}
