// Point d'entrée : connexion, navigation et compteur de validations.
import { api, el, session } from "./lib.js";
import { assistantView } from "./assistant.js";
import { accountView, approvalsView, documentsView, equipmentView, supervisionView, ticketsView } from "./views.js";

const $ = (id) => document.getElementById(id);
const ROUTES = {
  assistant: ["Assistant", assistantView, "question:poser"],
  validations: ["Validations", approvalsView, "tickets:preparer"],
  equipements: ["Équipements", equipmentView, "historique:lire"],
  tickets: ["Tickets", ticketsView, "tickets:lire"],
  manuels: ["Manuels", documentsView, null],
  supervision: ["Supervision", supervisionView, "audit:lire"],
  compte: ["Compte", accountView, null],
};
let user = null;
let conversation = null; // conservée quand on change d'écran
const allowed = ([, , permission]) => !permission || user.permissions.includes(permission);

async function refreshCount() {
  const badge = $("nav").querySelector("[data-count]");
  if (!badge) return;
  try { const rows = await api("/api/approvals"); badge.textContent = rows.length; badge.hidden = !rows.length; } catch { badge.hidden = true; }
}

async function navigate() {
  if (!user) return;
  const [name, id] = location.hash.slice(1).split("/");
  const key = ROUTES[name] && allowed(ROUTES[name]) ? name : "assistant";
  for (const link of $("nav").children) link.toggleAttribute("aria-current", link.dataset.key === key);
  const [title, build] = ROUTES[key];
  document.title = `${title} | MaintiDoc`;
  const view = $("view");
  if (key === "assistant") { conversation ??= build(user, refreshCount); return view.replaceChildren(conversation); }
  view.replaceChildren(el("div", { class: "sheet" }, el("p", { class: "muted" }, "Chargement")));
  const wanted = location.hash;
  let content;
  try { content = await build(user, refreshCount, id && decodeURIComponent(id)); }
  catch (error) { content = el("div", { class: "sheet" }, el("h1", {}, title), el("p", { class: "error" }, error.message)); }
  if (location.hash === wanted) { view.replaceChildren(content); view.scrollTop = 0; view.focus(); }
}

function showLogin(message = "") {
  session.set(""); user = conversation = null;
  $("shell").hidden = true; $("login").hidden = false;
  $("login-error").textContent = message;
  $("login-form").elements.username.focus();
}

function enter(profile) {
  user = profile;
  $("login").hidden = true; $("shell").hidden = false;
  $("who").textContent = `${user.name} (${user.role})`;
  $("nav").replaceChildren(...Object.entries(ROUTES).filter(([, r]) => allowed(r)).map(([key, [title]]) =>
    el("a", { href: `#${key}`, "data-key": key }, title, key === "validations" && el("span", { class: "count", "data-count": "", hidden: true }))));
  navigate(); refreshCount();
}

$("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget, button = form.querySelector("button");
  button.disabled = true;
  try {
    const result = await api("/api/login", { method: "POST", json: { username: form.elements.username.value, password: form.elements.password.value } });
    session.set(result.token); form.reset(); $("login-error").textContent = "";
    enter(result.user);
  } catch (error) { $("login-error").textContent = error.message; }
  button.disabled = false;
});
$("logout").addEventListener("click", () => showLogin());
session.whenExpired(() => showLogin("Votre session a expiré. Reconnectez-vous."));
addEventListener("hashchange", navigate);

if (session.active) api("/api/me").then(enter).catch((error) => showLogin(error.message)); else showLogin();
