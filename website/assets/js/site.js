const translations = [
  ["data-zh", null],
  ["data-zh-href", "href"],
  ["data-zh-src", "src"],
  ["data-zh-alt", "alt"],
  ["data-zh-aria-label", "aria-label"],
].flatMap(([translation, attribute]) =>
  Array.from(document.querySelectorAll(`[${translation}]`), (element) => ({
    element,
    attribute,
    en: attribute ? element.getAttribute(attribute) : element.textContent,
    zh: element.getAttribute(translation),
  })),
);

const languageSwitch = document.querySelector(".language-switch");
const languageButtons = languageSwitch.querySelectorAll("button");
const englishTitle = document.title;

function setLanguage(language) {
  if (document.documentElement.lang === language) return;

  const isChinese = language === "zh-CN";
  document.documentElement.lang = language;
  document.title = isChinese ? "账号自助服务平台 · Active Directory 和 OpenLDAP" : englishTitle;

  for (const { element, attribute, en, zh } of translations) {
    const text = isChinese ? zh : en;
    if (attribute) element.setAttribute(attribute, text);
    else element.textContent = text;
  }

  for (const button of languageButtons) {
    button.setAttribute("aria-pressed", String(button.dataset.language === language));
  }
}

for (const button of languageButtons) {
  button.addEventListener("click", () => setLanguage(button.dataset.language));
}
if (new URLSearchParams(location.search).get("lang") === "zh-CN") setLanguage("zh-CN");
languageSwitch.hidden = false;
