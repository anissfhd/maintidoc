// Visionneuse d'une page de manuel.
import { loadImage } from "./lib.js";

const $ = (id) => document.getElementById(id);
const dialog = $("page-dialog");
let current = null;

async function show(page) {
  if (!current || page < 1) return;
  try {
    await loadImage($("page-image"), `/api/documents/${encodeURIComponent(current.doc)}/pages/${page}?dpi=130`);
    current.page = page;
    $("page-number").textContent = `Page ${page}`;
    $("page-image").alt = `Page ${page} de ${current.title}`;
    document.querySelector(".page-scroll").scrollTop = 0;
  } catch { /* dernière page atteinte */ }
}

export function openPage(doc, title, page) {
  current = { doc, title, page };
  $("page-title").textContent = title;
  $("page-number").textContent = "Chargement";
  $("page-image").removeAttribute("src");
  dialog.showModal();
  show(page);
}
$("page-prev").addEventListener("click", () => show(current.page - 1));
$("page-next").addEventListener("click", () => show(current.page + 1));
$("page-close").addEventListener("click", () => dialog.close());
dialog.addEventListener("click", (e) => { if (e.target === dialog) dialog.close(); });
dialog.addEventListener("keydown", (e) => {
  if (e.key === "ArrowLeft") show(current.page - 1);
  if (e.key === "ArrowRight") show(current.page + 1);
});
