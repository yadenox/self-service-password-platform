const translations = [
  ["data-en", null],
  ["data-en-href", "href"],
  ["data-en-poster", "poster"],
  ["data-en-src", "src"],
  ["data-en-height", "height"],
  ["data-en-alt", "alt"],
  ["data-en-aria-label", "aria-label"],
  ["data-en-content", "content"],
].flatMap(([translation, attribute]) =>
  Array.from(document.querySelectorAll(`[${translation}]`), (element) => ({
    element,
    attribute,
    chinese: attribute ? element.getAttribute(attribute) : element.textContent,
    english: element.getAttribute(translation),
  })),
);

const languageSwitch = document.querySelector(".language-switch");
const languageButtons = languageSwitch.querySelectorAll("button");

for (const image of document.querySelectorAll(".project-badge img")) {
  const reflectLoad = () => {
    const loaded = image.complete && image.naturalWidth > 0 && image.currentSrc === image.src;
    image.parentElement.classList.toggle("badge-image-loaded", loaded);
  };
  image.addEventListener("load", reflectLoad);
  image.addEventListener("error", reflectLoad);
  reflectLoad();
}

function setLanguage(language) {
  if (document.documentElement.lang === language) return;

  const isEnglish = language === "en";
  document.documentElement.lang = language;

  for (const { element, attribute, chinese, english } of translations) {
    const value = isEnglish ? english : chinese;
    if (attribute === "src" && value !== element.getAttribute(attribute)) {
      element.closest(".project-badge")?.classList.remove("badge-image-loaded");
    }
    if (attribute) element.setAttribute(attribute, value);
    else element.textContent = value;
  }

  for (const button of languageButtons) {
    button.setAttribute("aria-pressed", String(button.dataset.language === language));
  }
}

function readLanguage() {
  const language = new URLSearchParams(location.search).get("lang");
  setLanguage(language === "en" ? "en" : "zh-CN");
}

for (const button of languageButtons) {
  button.addEventListener("click", () => {
    const language = button.dataset.language;
    const url = new URL(location.href);
    url.searchParams.set("lang", language);
    if (url.href === location.href) return;

    if (url.protocol === "file:") {
      location.replace(url);
      return;
    }

    history.replaceState(history.state, "", url);
    setLanguage(language);
  });
}
window.addEventListener("popstate", readLanguage);
readLanguage();
languageSwitch.hidden = false;
