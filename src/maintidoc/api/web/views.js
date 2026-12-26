// Écrans de consultation et d'administration.
import { api, date, el, emptyState, icon, moment, number, request, table } from "./lib.js";
import { approvalCard } from "./assistant.js";
import { openPage } from "./viewer.js";

const level = (value) => el("span", { class: `level ${value}` }, value);
const sheet = (title, intro, ...content) => el("div", { class: "sheet" }, el("div", { class: "head" }, el("h1", {}, title), intro && el("p", { class: "muted" }, intro)), ...content);
const fail = (node, error) => node.replaceChildren(el("p", { class: "error" }, error.message));

export async function approvalsView(user, refreshCount) {
  const rows = await api("/api/approvals");
  return sheet("Validations", "Aucun ticket n'est créé sans décision humaine.",
    rows.length ? el("div", { class: "stack" }, rows.map((r) => el("section", { class: "stack" },
      el("p", { class: "note" }, `Préparé par ${r.requester} le ${moment(r.created_at)}`),
      approvalCard({ id: r.id, draft: r.draft }, user, refreshCount)))) : emptyState("validations", "Aucun ticket en attente", "Demandez à l'assistant de préparer un ticket : il apparaîtra ici pour être validé ou rejeté."));
}

export async function equipmentView(_, __, id) {
  if (id) return equipmentDetail(id);
  const results = el("div"), count = el("p", { class: "note", role: "status" });
  const input = el("input", { type: "search", placeholder: "N611SK, BOEING, A321", "aria-label": "Immatriculation, constructeur ou modèle" });
  const load = async () => {
    try {
      const rows = await api(`/api/equipment?q=${encodeURIComponent(input.value)}`);
      count.textContent = rows.length < 30 ? `${rows.length} appareil(s)` : "30 premiers résultats, les plus signalés d'abord";
      results.replaceChildren(table([
        ["Appareil", (r) => el("a", { href: `#equipements/${r.id}` }, r.id)], ["Constructeur", (r) => r.make], ["Modèle", (r) => r.model],
        ["Heures de vol", (r) => (r.total_time ? number(r.total_time) : "inconnu"), "right"], ["Rapports", (r) => number(r.reports), "right"],
        ["Tickets ouverts", (r) => number(r.open_tickets), "right"], ["Dernier rapport", (r) => date(r.last_event), "tight"],
      ], rows, "Aucun appareil ne correspond. Essayez une partie de l'immatriculation."));
    } catch (error) { fail(results, error); }
  };
  await load();
  return sheet("Équipements", "Flotte et défauts issus des rapports publics FAA de 2024 à 2026.",
    el("form", { class: "filters", onsubmit: (e) => { e.preventDefault(); load(); } }, input, el("button", { class: "primary" }, "Rechercher"), count), results);
}

async function equipmentDetail(id) {
  const data = await api(`/api/equipment/${encodeURIComponent(id)}`);
  const e = data.equipment;
  const page = sheet(e.id, `${e.make} ${e.model}, numéro de série ${e.serial || "inconnu"}`,
    el("dl", { class: "facts" }, [["Heures de vol", e.total_time ? number(e.total_time) : "inconnu"], ["Cycles", e.total_cycles ? number(e.total_cycles) : "inconnu"], ["Rapports", number(data.total)], ["Tickets ouverts", number(data.tickets.length)]].map(([k, v]) => el("div", {}, el("dt", {}, k), el("dd", {}, v)))),
    el("section", { class: "panel" }, el("h2", {}, "Systèmes les plus touchés"),
      el("div", { class: "bars" }, data.chapters.flatMap((c) => [el("span", {}, `${c.name} (ATA ${c.chapter})`), el("progress", { max: data.chapters[0].n, value: c.n, "aria-label": c.name }), el("span", { class: "num" }, number(c.n))]))),
    data.tickets.length > 0 && el("section", { class: "stack" }, el("h2", {}, "Tickets ouverts"), ticketTable(data.tickets)),
    el("section", { class: "stack" }, el("h2", {}, "Derniers rapports"),
      el("ul", { class: "history" }, data.events.map((h) => el("li", {},
        el("time", {}, date(h.date)), el("div", {}, el("strong", {}, `${h.ata_name} (ATA ${h.ata})`), " ", el("span", { class: "note", lang: "en" }, [h.part, h.condition].filter(Boolean).join(", ").toLowerCase())), el("p", { lang: "en" }, h.description))))));
  page.prepend(el("a", { class: "back", href: "#equipements" }, icon("retour"), "Tous les équipements"));
  return page;
}

const ticketTable = (rows, empty = "Aucun ticket ouvert.") => table([
  ["Ticket", (t) => t.id, "tight"], ["Appareil", (t) => el("a", { href: `#equipements/${t.equipment_id}` }, t.equipment_id)], ["Priorité", (t) => level(t.priority)],
  ["Défaut", (t) => el("details", {}, el("summary", {}, t.title), el("p", { class: "note" }, t.description))], ["Ouvert le", (t) => date(t.created_at), "tight"], ["Origine", (t) => (t.approved_by ? `validé par ${t.approved_by}` : t.source === "FAA SDR" ? "rapport FAA" : t.source)],
], rows, empty);

/** Champ qui filtre une liste déjà chargée. */
function filterable(label, rows, text, render) {
  const place = el("div"), count = el("p", { class: "note", role: "status" });
  const input = el("input", { type: "search", placeholder: label, "aria-label": label });
  const show = () => {
    const wanted = input.value.trim().toLowerCase(), kept = rows.filter((r) => text(r).toLowerCase().includes(wanted));
    count.textContent = wanted ? `${kept.length} sur ${rows.length}` : "";
    place.replaceChildren(render(kept));
  };
  input.addEventListener("input", show); show();
  return [el("div", { class: "filters" }, input, count), place];
}

export async function ticketsView() {
  const data = await api("/api/tickets");
  return sheet("Tickets ouverts", `${number(data.total)} tickets, dont les ${data.tickets.length} plus prioritaires ci-dessous. L'origine « rapport FAA » désigne des travaux déclarés différés.`,
    ...filterable(`Filtrer ces ${data.tickets.length} tickets`, data.tickets, (t) => [t.id, t.equipment_id, t.priority, t.title, t.description].join(" "), (kept) => ticketTable(kept, "Aucun de ces tickets ne correspond.")));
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
  const upload = el("form", { onsubmit: async (event) => {
    event.preventDefault();
    const form = event.currentTarget, button = form.querySelector("button");
    button.disabled = true; message.textContent = "Indexation en cours. Un gros manuel peut prendre plusieurs minutes.";
    try {
      const report = await (await request("/api/documents", { method: "POST", body: new FormData(form) })).json();
      message.textContent = report.skipped ? "Ce fichier est déjà indexé." : `Manuel indexé : ${report.pages} page(s), ${report.passages} passage(s), ${report.figures} figure(s).`;
      form.reset();
      rows.splice(0, rows.length, ...await api("/api/documents"));
      page.querySelector(".head p").textContent = intro();
      page.querySelector("input[type=search]").dispatchEvent(new Event("input")); // réaffiche la liste
    } catch (error) { message.textContent = error.message; }
    button.disabled = false;
  } },
    el("div", { class: "filters" }, el("label", {}, "Fichier PDF", el("input", { type: "file", name: "file", accept: "application/pdf", required: true })), el("label", {}, "Titre", el("input", { name: "title", required: true, minLength: 3, maxLength: 160 })),
      el("label", {}, "Diffusion", Object.assign(select("interne"), { name: "classification" })), el("button", { class: "primary" }, "Indexer")));
  const intro = () => `${rows.length} manuels accessibles avec votre rôle (${user.role}).`;
  const page = sheet("Manuels", intro(), manage && el("details", { class: "panel" }, el("summary", {}, "Ajouter un manuel"), upload), message,
    ...filterable("Filtrer les manuels", rows, (r) => `${r.title} ${r.source}`, (kept) => table([
      ["Manuel", (r) => el("div", {}, el("button", { type: "button", class: "link", onclick: () => openPage(r.id, r.title, 1) }, r.title), el("p", { class: "note" }, r.source))],
      ["Diffusion", (r) => { if (!manage) return level(r.classification); const s = select(r.classification); s.addEventListener("change", () => { r.classification = s.value; change(r, s.value); }); return s; }],
      ["Pages", (r) => number(r.pages), "right"], ["Passages", (r) => number(r.passages), "right"], ["Figures", (r) => number(r.figures), "right"],
      ["Version", (r) => r.version, "right"],
    ], kept, rows.length ? "Aucun manuel ne correspond." : "Aucun manuel n'est indexé.")));
  return page;
}

const percent = (value) => `${(value * 100).toLocaleString("fr-FR", { minimumFractionDigits: 1, maximumFractionDigits: 1 })} %`;

// Libellés du journal ; une valeur inconnue s'affiche telle quelle.
const ACTIONS = { question: "question", connexion: "connexion", validation: "validation", acces: "accès", depot_document: "ajout d'un manuel", suppression_document: "suppression d'un manuel", liaison_telegram: "liaison Telegram", creation_ticket: "création de ticket" };
const OUTCOMES = { ok: ["réussi", "good"], echec: ["échec", "bad"], refus: ["bloqué", "bad"], refuse: ["refusé", "bad"], refusee: ["refusée", "bad"], rejetee: ["rejetée", ""], validation_requise: ["à valider", "haute"], ticket_cree: ["ticket créé", "good"], erreur: ["erreur", "bad"] };
const outcome = (value) => { const [text, kind] = OUTCOMES[value] ?? [value.replaceAll("_", " "), ""]; return el("span", { class: `level ${kind}` }, text); };
const detail = (value) => Object.entries(value).filter(([, v]) => v !== null && v !== "" && !(Array.isArray(v) && !v.length))
  .map(([k, v]) => (k === "pages" && Array.isArray(v) ? `${v.length} pages lues` : k === "secondes" ? `${v.toLocaleString("fr-FR")} s` : `${k} : ${Array.isArray(v) ? v.join(", ") : v}`)).join(", ");

export async function supervisionView() {
  const [status, audit, evaluation] = await Promise.all([api("/api/status"), api("/api/audit?limit=60"), api("/api/evaluation")]);
  const retrieval = evaluation.recherche_test;
  const inService = (r) => r.nom.includes("reranker") && r.nom.includes("adapté") === (status.reranker === "reranker_adapte");
  return sheet("Supervision", "État du système, qualité mesurée et journal d'activité.",
    el("dl", { class: "facts" }, [
      ["Modèle", status.modele === "extractif" ? "aucun (extraits exacts)" : status.modele_pret ? status.modele : `${status.modele} (absent)`], ["Passages", number(status.index.passages)], ["Figures", number(status.index.figures)],
      ["Rapports FAA", status.maintenance ? number(status.maintenance.rapports) : "serveur MCP arrêté"], ["Journal", audit.intact ? "intact" : "ALTÉRÉ"],
    ].map(([k, v]) => el("div", {}, el("dt", {}, k), el("dd", { class: String(v).length > 12 && "small" }, v)))),
    retrieval && el("section", { class: "stack" }, el("h2", {}, "Qualité de la recherche"),
      el("p", { class: "muted" }, `${retrieval.questions} questions en français annotées par des humains (ViDoRe V3), sur des manuels jamais vus par le reranker adapté.`),
      table([["Configuration", (r) => (inService(r) ? [`${r.nom} `, el("span", { class: "level good" }, "en service")] : r.nom)], ["Recall@5", (r) => percent(r.recall_5), "right"], ["nDCG@5", (r) => percent(r.ndcg_5), "right"], ["MRR@10", (r) => [el("progress", { max: 1, value: r.mrr_10, "aria-hidden": "true" }), percent(r.mrr_10)], "right"], ["Secondes", (r) => r.secondes.toLocaleString("fr-FR"), "right"]], retrieval.configurations, "", (r) => inService(r) && "current")),
    el("section", { class: "stack" }, el("h2", {}, "Journal d'activité"), el("p", { class: "muted" }, "Le texte des questions n'est jamais enregistré ici, seulement une empreinte."),
      table([["Date", (r) => moment(r.at), "tight"], ["Acteur", (r) => r.actor], ["Action", (r) => ACTIONS[r.action] ?? r.action.replaceAll("_", " ")], ["Résultat", (r) => outcome(r.outcome)],
        ["Détail", (r) => el("span", { class: "note" }, detail(r.detail))]], audit.events, "Aucune activité.")));
}

export async function accountView(user) {
  const place = el("div", { class: "stack" });
  const create = async () => {
    try {
      const { code, minutes } = await api("/api/telegram/code", { method: "POST" });
      const command = el("strong", {}, `/lier ${code}`);
      const copy = el("button", { type: "button", onclick: async () => { try { await navigator.clipboard.writeText(`/lier ${code}`); copy.textContent = "Copié"; } catch { getSelection().selectAllChildren(command); copy.textContent = "Sélectionnée : faites Ctrl+C"; } } }, "Copier la commande");
      place.replaceChildren(el("div", { class: "code" }, el("strong", {}, code), copy), el("p", {}, "Envoyez ce message au bot dans les ", `${minutes} minutes : `, command));
    } catch (error) { fail(place, error); }
  };
  const admin = user.permissions.includes("utilisateurs:gerer");
  const users = admin ? await api("/api/users") : [];
  const message = el("p", { class: "note", role: "status" });
  const update = async (name, json) => { try { await api(`/api/users/${encodeURIComponent(name)}`, { method: "PATCH", json }); message.textContent = `Compte ${name} modifié.`; } catch (error) { message.textContent = error.message; } };
  return sheet("Compte", `Connecté en tant que ${user.username}, rôle ${user.role}.`,
    el("section", { class: "panel" }, el("h2", {}, "Telegram"), el("p", {}, "Liez votre compte pour poser vos questions et valider vos tickets depuis Telegram, avec les mêmes droits."),
      el("ol", { class: "guide" }, el("li", {}, "Obtenez un code ci-dessous."), el("li", {}, "Ouvrez le bot MaintiDoc dans Telegram, en conversation privée."), el("li", {}, "Envoyez-lui la commande affichée. Il confirme la liaison.")),
      el("div", {}, el("button", { class: "primary", onclick: create }, "Obtenir un code")), place),
    admin && el("section", { class: "stack" }, el("h2", {}, "Utilisateurs"), message, table([
      ["Identifiant", (u) => u.username], ["Nom", (u) => u.name],
      ["Rôle", (u) => { const s = el("select", { "aria-label": `Rôle de ${u.username}`, disabled: u.username === user.username }, ["lecteur", "technicien", "superviseur", "admin"].map((r) => el("option", { value: r, selected: r === u.role }, r))); s.addEventListener("change", () => update(u.username, { role: s.value })); return s; }],
      ["Actif", (u) => { const c = el("input", { type: "checkbox", checked: Boolean(u.active), disabled: u.username === user.username, "aria-label": `Compte ${u.username} actif` }); c.addEventListener("change", () => update(u.username, { active: c.checked })); return c; }],
    ], users, "")));
}
