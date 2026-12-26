// Écrans de consultation et d'administration.
import { api, date, el, moment, number, request, table } from "./lib.js";
import { approvalCard } from "./assistant.js";
import { openPage } from "./viewer.js";

const level = (value) => el("span", { class: `level ${value}` }, value);
const sheet = (title, intro, ...content) => el("div", { class: "sheet" }, el("div", {}, el("h1", {}, title), intro && el("p", { class: "muted" }, intro)), ...content);
const fail = (node, error) => node.replaceChildren(el("p", { class: "error" }, error.message));

export async function approvalsView(user, refreshCount) {
  const rows = await api("/api/approvals");
  return sheet("Validations", "Aucun ticket n'est créé sans décision humaine.",
    rows.length ? el("div", { class: "stack" }, rows.map((r) => el("section", { class: "stack" },
      el("p", { class: "note" }, `Préparé par ${r.requester} le ${moment(r.created_at)}`),
      approvalCard({ id: r.id, draft: r.draft }, user, refreshCount)))) : el("p", {}, "Aucun ticket n'attend de validation."));
}

export async function equipmentView(_, __, id) {
  if (id) return equipmentDetail(id);
  const results = el("div");
  const input = el("input", { type: "search", placeholder: "N611SK, BOEING, A321", "aria-label": "Immatriculation, constructeur ou modèle" });
  const load = async () => {
    try {
      const rows = await api(`/api/equipment?q=${encodeURIComponent(input.value)}`);
      results.replaceChildren(table("", [
        ["Appareil", (r) => el("a", { href: `#equipements/${r.id}` }, r.id)], ["Constructeur", (r) => r.make], ["Modèle", (r) => r.model],
        ["Heures de vol", (r) => (r.total_time ? number(r.total_time) : "inconnu"), "right"], ["Rapports", (r) => number(r.reports), "right"],
        ["Tickets ouverts", (r) => number(r.open_tickets), "right"], ["Dernier rapport", (r) => date(r.last_event)],
      ], rows, "Aucun appareil ne correspond. Essayez une partie de l'immatriculation."));
    } catch (error) { fail(results, error); }
  };
  await load();
  return sheet("Équipements", "Flotte et défauts issus des rapports publics FAA de 2024 à 2026.",
    el("form", { class: "filters", onsubmit: (e) => { e.preventDefault(); load(); } }, input, el("button", { class: "primary" }, "Rechercher")), results);
}

async function equipmentDetail(id) {
  const data = await api(`/api/equipment/${encodeURIComponent(id)}`);
  const e = data.equipment;
  return sheet(e.id, `${e.make} ${e.model}, numéro de série ${e.serial || "inconnu"}`,
    el("dl", { class: "facts" }, [["Heures de vol", e.total_time ? number(e.total_time) : "inconnu"], ["Cycles", e.total_cycles ? number(e.total_cycles) : "inconnu"], ["Rapports", number(data.total)], ["Tickets ouverts", number(data.tickets.length)]].map(([k, v]) => el("div", {}, el("dt", {}, k), el("dd", {}, v)))),
    el("section", { class: "panel" }, el("h2", {}, "Systèmes les plus touchés"),
      el("div", { class: "bars" }, data.chapters.flatMap((c) => [el("span", {}, `${c.name} (ATA ${c.chapter})`), el("progress", { max: data.chapters[0].n, value: c.n, "aria-label": c.name }), el("span", { class: "num" }, number(c.n))]))),
    data.tickets.length > 0 && el("section", { class: "stack" }, el("h2", {}, "Tickets ouverts"), ticketTable(data.tickets)),
    el("section", { class: "stack" }, el("h2", {}, "Derniers rapports"),
      el("ul", { class: "history" }, data.events.map((h) => el("li", {},
        el("strong", {}, `${date(h.date)}, ${h.ata_name} (ATA ${h.ata})`), el("span", { class: "note" }, [h.part, h.condition].filter(Boolean).join(", ").toLowerCase()), el("span", { lang: "en" }, h.description))))),
    el("p", {}, el("a", { href: "#equipements" }, "Tous les équipements")));
}

const ticketTable = (rows) => table("", [
  ["Ticket", (t) => t.id], ["Appareil", (t) => el("a", { href: `#equipements/${t.equipment_id}` }, t.equipment_id)], ["Priorité", (t) => level(t.priority)],
  ["Défaut", (t) => el("details", {}, el("summary", {}, t.title), el("p", { class: "note" }, t.description))], ["Ouvert le", (t) => date(t.created_at)], ["Origine", (t) => (t.approved_by ? `validé par ${t.approved_by}` : t.source)],
], rows, "Aucun ticket ouvert.");

export async function ticketsView() {
  const data = await api("/api/tickets");
  return sheet("Tickets ouverts", `${number(data.total)} tickets, dont les ${data.tickets.length} plus prioritaires ci-dessous. Ceux marqués « FAA SDR » sont des travaux déclarés différés dans les rapports.`, ticketTable(data.tickets));
}

export async function documentsView(user, refresh) {
  const rows = await api("/api/documents");
  const manage = user.permissions.includes("documents:gerer");
  const message = el("p", { class: "note", role: "status" });
  const change = async (r, value) => {
    try { await api(`/api/documents/${encodeURIComponent(r.id)}`, { method: "PATCH", json: { classification: value } }); message.textContent = `${r.title} : diffusion « ${value} ».`; }
    catch (error) { message.textContent = error.message; }
  };
  const levels = ["public", "interne", "restreint"];
  const select = (value) => el("select", { "aria-label": "Diffusion" }, levels.map((l) => el("option", { value: l, selected: l === value }, l)));
  const upload = el("form", { class: "panel", onsubmit: async (event) => {
    event.preventDefault();
    const form = event.currentTarget, button = form.querySelector("button");
    button.disabled = true; message.textContent = "Indexation en cours. Un gros manuel peut prendre plusieurs minutes.";
    try {
      const report = await (await request("/api/documents", { method: "POST", body: new FormData(form) })).json();
      message.textContent = report.skipped ? "Ce fichier est déjà indexé." : `Manuel indexé : ${report.pages} pages, ${report.passages} passages, ${report.figures} figures.`;
      form.reset();
    } catch (error) { message.textContent = error.message; }
    button.disabled = false;
  } }, el("h2", {}, "Ajouter un manuel"),
    el("div", { class: "filters" }, el("label", {}, "Fichier PDF", el("input", { type: "file", name: "file", accept: "application/pdf", required: true })), el("label", {}, "Titre", el("input", { name: "title", required: true, minLength: 3, maxLength: 160 })),
      el("label", {}, "Diffusion", Object.assign(select("interne"), { name: "classification" })), el("button", { class: "primary" }, "Indexer")));
  return sheet("Manuels", `${rows.length} manuels accessibles avec votre rôle (${user.role}).`, manage && upload, message,
    table("", [
      ["Manuel", (r) => el("button", { type: "button", class: "quiet", onclick: () => openPage(r.id, r.title, 1) }, r.title)],
      ["Diffusion", (r) => { if (!manage) return level(r.classification); const s = select(r.classification); s.addEventListener("change", () => change(r, s.value)); return s; }],
      ["Pages", (r) => number(r.pages), "right"], ["Passages", (r) => number(r.passages), "right"], ["Figures", (r) => number(r.figures), "right"],
      ["Version", (r) => r.version, "right"], ["Source", (r) => r.source],
    ], rows, "Aucun manuel n'est indexé."));
}

const percent = (value) => `${(value * 100).toLocaleString("fr-FR", { maximumFractionDigits: 1 })} %`;

export async function supervisionView() {
  const [status, audit, evaluation] = await Promise.all([api("/api/status"), api("/api/audit?limit=60"), api("/api/evaluation")]);
  const retrieval = evaluation.recherche_test;
  return sheet("Supervision", "",
    el("dl", { class: "facts" }, [
      ["Modèle", status.modele === "extractif" ? "aucun (extraits exacts)" : status.modele_pret ? status.modele : `${status.modele} (absent)`], ["Passages", number(status.index.passages)], ["Figures", number(status.index.figures)],
      ["Rapports FAA", status.maintenance ? number(status.maintenance.rapports) : "serveur MCP arrêté"], ["Journal", audit.intact ? "intact" : "ALTÉRÉ"],
    ].map(([k, v]) => el("div", {}, el("dt", {}, k), el("dd", {}, v)))),
    retrieval && el("section", { class: "stack" }, el("h2", {}, "Qualité de la recherche"),
      el("p", { class: "muted" }, `${retrieval.questions} questions en français annotées par des humains (ViDoRe V3), sur des manuels jamais vus par le reranker adapté.`),
      table("", [["Configuration", (r) => r.nom], ["Recall@5", (r) => percent(r.recall_5), "right"], ["nDCG@5", (r) => percent(r.ndcg_5), "right"], ["MRR@10", (r) => percent(r.mrr_10), "right"], ["Secondes", (r) => r.secondes.toLocaleString("fr-FR"), "right"]], retrieval.configurations, "")),
    el("section", { class: "stack" }, el("h2", {}, "Journal d'activité"), el("p", { class: "muted" }, "Le texte des questions n'est jamais enregistré ici, seulement une empreinte."),
      table("", [["Date", (r) => moment(r.at)], ["Acteur", (r) => r.actor], ["Action", (r) => r.action.replaceAll("_", " ")], ["Résultat", (r) => r.outcome.replaceAll("_", " ")],
        ["Détail", (r) => Object.entries(r.detail).filter(([, v]) => v !== null && v !== "" && !(Array.isArray(v) && !v.length)).map(([k, v]) => `${k} : ${Array.isArray(v) ? v.join(", ") : v}`).join(" ; ")]], audit.events, "Aucune activité.")));
}

export async function accountView(user) {
  const place = el("div", { class: "stack" });
  const create = async () => {
    try {
      const { code, minutes } = await api("/api/telegram/code", { method: "POST" });
      place.replaceChildren(el("p", { class: "code" }, code), el("p", {}, `Envoyez « /lier ${code} » au bot dans les ${minutes} minutes.`));
    } catch (error) { fail(place, error); }
  };
  const admin = user.permissions.includes("utilisateurs:gerer");
  const users = admin ? await api("/api/users") : [];
  const message = el("p", { class: "note", role: "status" });
  const update = async (name, json) => { try { await api(`/api/users/${encodeURIComponent(name)}`, { method: "PATCH", json }); message.textContent = `Compte ${name} modifié.`; } catch (error) { message.textContent = error.message; } };
  return sheet("Compte", `${user.name}, rôle ${user.role}`,
    el("section", { class: "panel" }, el("h2", {}, "Telegram"), el("p", {}, "Liez votre compte pour poser vos questions et valider vos tickets depuis Telegram, avec les mêmes droits."),
      el("div", {}, el("button", { class: "primary", onclick: create }, "Obtenir un code")), place),
    admin && el("section", { class: "stack" }, el("h2", {}, "Utilisateurs"), message, table("", [
      ["Identifiant", (u) => u.username], ["Nom", (u) => u.name],
      ["Rôle", (u) => { const s = el("select", { "aria-label": `Rôle de ${u.username}`, disabled: u.username === user.username }, ["lecteur", "technicien", "superviseur", "admin"].map((r) => el("option", { value: r, selected: r === u.role }, r))); s.addEventListener("change", () => update(u.username, { role: s.value })); return s; }],
      ["Actif", (u) => { const c = el("input", { type: "checkbox", checked: Boolean(u.active), disabled: u.username === user.username, "aria-label": `Compte ${u.username} actif` }); c.addEventListener("change", () => update(u.username, { active: c.checked })); return c; }],
    ], users, "")));
}
