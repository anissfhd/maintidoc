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

export function table(caption, columns, rows, empty) {
  if (!rows.length) return el("p", { class: "muted" }, empty);
  return el("div", { class: "scroll" }, el("table", {},
    caption && el("caption", {}, caption),
    el("thead", {}, el("tr", {}, columns.map(([title, , kind]) => el("th", { scope: "col", class: kind }, title)))),
    el("tbody", {}, rows.map((row) => el("tr", {}, columns.map(([, cell, kind]) => el("td", { class: kind }, cell(row))))))));
}
