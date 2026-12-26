// Chargé avant la page : applique le thème choisi (ou celui du système) sans clignotement.
document.documentElement.dataset.theme =
  localStorage.getItem("maintidoc.theme") || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
