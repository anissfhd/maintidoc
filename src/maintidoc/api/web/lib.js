// Outils communs : appels à l'API, création d'éléments et mise en forme sûre du texte.

let token = sessionStorage.getItem("maintidoc.token") || "";
let onExpired = () => {};

export const session = {
  get active() { return Boolean(token); },
  set(value) { token = value; value ? sessionStorage.setItem("maintidoc.token", value) : sessionStorage.removeItem("maintidoc.token"); },
  whenExpired(callback) { onExpired = callback; },
};

export async function request(path, { method = "GET", json, body, signal } = {}) {
  const headers = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  if (json !== undefined) { headers["Content-Type"] = "application/json"; body = JSON.stringify(json); }
  let response;
  try { response = await fetch(path, { method, headers, body, signal }); }
  catch (error) { if (error.name === "AbortError") throw error; throw new Error("Le serveur MaintiDoc ne répond pas. Vérifiez qu'il est lancé."); }
  if (response.ok) return response;
  if (response.status === 401 && token) { onExpired(); throw new Error("Votre session a expiré. Reconnectez-vous."); }
  let detail = "";
  try { detail = (await response.json()).detail; } catch { /* réponse sans JSON */ }
  throw new Error(typeof detail === "string" && detail ? detail : `La demande a échoué (${response.status}).`);
}

export const api = async (path, options) => {
  const response = await request(path, options);
  return response.status === 204 ? null : response.json();
};

/** Crée un élément. Les enfants texte passent par textContent : aucun HTML venu des données n'est interprété. */
export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key === "class") node.className = value;
    else if (key in node && !["list", "form"].includes(key)) node[key] = value;
    else node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

const ICONS = {
  assistant: "M4 5h16v11H9l-5 4z M8 9h8 M8 12h5",
  validations: "M9 12l2 2 4-5 M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z",
  equipements: "M10.5 13.5L3 11l1.5-1.5 7 .5L16 5.500a2 2 0 0 1 2.800 2.800L14 13l.5 7L13 21.500z M10.500 13.500l-3.500 3.500 M7 17l-3-.5 M7 17l.5 3",
  tickets: "M8 4h8v3H8z M8 5.500H5V21h14V5.500h-3 M9 12h6 M9 16h4",
  manuels: "M4 5c3-1 6-.5 8 1.500C14 4.500 17 4 20 5v13c-3-1-6-.5-8 1.500-2-2-5-2.500-8-1.500z M12 6.500v13",
  supervision: "M4 20V4 M4 20h16 M8 16v-4 M12 16V8 M16 16v-6",
  compte: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8z M4 21c.5-4 3.500-6 8-6s7.500 2 8 6",
  photo: "M4 7h4l1.500-2h5L16 7h4v12H4z M12 16a3.200 3.200 0 1 0 0-6.400 3.200 3.200 0 0 0 0 6.400z",
  soleil: "M12 16a4 4 0 1 0 0-8 4 4 0 0 0 0 8z M12 2v2 M12 20v2 M2 12h2 M20 12h2 M5 5l1.400 1.400 M17.600 17.600L19 19 M5 19l1.400-1.400 M17.600 6.400L19 5",
  lune: "M20 14.500A8.500 8.500 0 0 1 9.500 4 8.500 8.500 0 1 0 20 14.500z",
  sortie: "M10 4H5v16h5 M14 8l4 4-4 4 M18 12H9",
  retour: "M14 6l-6 6 6 6",
};

/** Icône décorative : le texte voisin ou l'attribut aria-label porte le sens. */
export function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("class", "icon"); svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  path.setAttribute("d", ICONS[name]); svg.append(path);
  return svg;
}

/** Les images sont protégées par le jeton : on les charge puis on les affiche depuis la mémoire. */
export async function loadImage(img, path) {
  img.dataset.path = path;
  const url = URL.createObjectURL(await (await request(path)).blob());
  if (img.dataset.path !== path) return URL.revokeObjectURL(url);
  if (img.src.startsWith("blob:")) URL.revokeObjectURL(img.src);
  img.src = url;
}

function inline(text, cite) {
  const nodes = [];
  for (const part of text.split(/(\*\*[^*]+\*\*|\[\d{1,2}(?:\s*[,;]\s*\d{1,2})*\])/)) {
    if (!part) continue;
    if (part.startsWith("**")) nodes.push(el("strong", {}, part.slice(2, -2)));
    else if (/^\[\d/.test(part) && cite) nodes.push(...part.match(/\d+/g).map((n) => cite(Number(n))));
    else nodes.push(part);
  }
  return nodes;
}

/** Sous-ensemble de Markdown : paragraphes, listes, gras et citations [n]. */
export function richText(text, cite) {
  const blocks = [];
  let list = null;
  for (const raw of text.split("\n")) {
    const line = raw.trim();
    if (!line) { list = null; continue; }
    const item = line.match(/^(?:[-*•]|(\d+)[.)])\s+(.*)$/);
    if (item) {
      const tag = item[1] ? "ol" : "ul";
      if (!list || list.localName !== tag) { list = el(tag, item[1] ? { start: Number(item[1]) } : {}); blocks.push(list); }
      list.append(el("li", {}, inline(item[2], cite)));
    } else { list = null; blocks.push(el("p", {}, inline(line.replace(/^#+\s*/, ""), cite))); }
  }
  return blocks;
}

export const number = (value) => (value ?? 0).toLocaleString("fr-FR");
export const date = (value) => new Date(value).toLocaleDateString("fr-FR", { day: "2-digit", month: "2-digit", year: "numeric" });
export const moment = (value) => new Date(value).toLocaleString("fr-FR", { dateStyle: "short", timeStyle: "short" });

export const emptyState = (name, title, text) => el("div", { class: "empty" }, icon(name), el("h2", {}, title), text && el("p", { class: "muted" }, text));

export function table(columns, rows, empty, rowClass = () => null) {
  if (!rows.length) return el("p", { class: "muted" }, empty);
  return el("div", { class: "scroll" }, el("table", {},
    el("thead", {}, el("tr", {}, columns.map(([title, , kind]) => el("th", { scope: "col", class: kind }, title)))),
    el("tbody", {}, rows.map((row) => el("tr", { class: rowClass(row) }, columns.map(([, cell, kind]) => el("td", { class: kind }, cell(row))))))));
}
