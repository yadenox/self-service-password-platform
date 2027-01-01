const translations = [
  ["data-en", null],
  ["data-en-href", "href"],
  ["data-en-poster", "poster"],
  ["data-en-src", "src"],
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

function pauseVideos(container) {
  for (const video of container.querySelectorAll("video")) {
    if (!video.paused) video.pause();
  }
}

for (const tabset of document.querySelectorAll("[data-tabset]")) {
  const tablist = tabset.querySelector(":scope > [data-tablist]");
  const entries = Array.from(tablist.querySelectorAll("a"), (tab) => ({
    tab,
    panel: document.getElementById(tab.hash.slice(1)),
  }));

  function select(entry) {
    for (const { tab, panel } of entries) {
      const active = panel === entry.panel;
      if (!active && !panel.hidden) pauseVideos(panel);
      panel.hidden = !active;
      tab.tabIndex = active ? 0 : -1;
      tab.setAttribute("aria-selected", String(active));
    }
  }

  function activate(entry) {
    select(entry);
    const url = new URL(location.href);
    url.hash = entry.panel.id;
    history.replaceState(history.state, "", url);
  }

  function entryForFragment() {
    const target = document.getElementById(location.hash.slice(1));
    return entries.find(({ panel }) => panel.contains(target));
  }

  tablist.setAttribute("role", "tablist");
  for (const [index, entry] of entries.entries()) {
    const { tab, panel } = entry;
    tab.id = `${panel.id}-tab`;
    tab.setAttribute("role", "tab");
    tab.setAttribute("aria-controls", panel.id);
    panel.setAttribute("role", "tabpanel");
    panel.setAttribute("aria-labelledby", tab.id);
    panel.tabIndex = 0;
    tab.addEventListener("click", (event) => {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      activate(entry);
    });
    tab.addEventListener("keydown", (event) => {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      const nextIndex = {
        ArrowLeft: (index + entries.length - 1) % entries.length,
        ArrowRight: (index + 1) % entries.length,
        Home: 0,
        End: entries.length - 1,
        " ": index,
      };
      if (!Object.hasOwn(nextIndex, event.key)) return;
      event.preventDefault();
      const next = entries[nextIndex[event.key]];
      activate(next);
      next.tab.focus();
    });
  }
  select(entryForFragment() ?? entries.find(({ panel }) => panel.hasAttribute("data-default")));
  tabset.setAttribute("data-tabbed", "");
  window.addEventListener("hashchange", () => {
    const entry = entryForFragment();
    if (entry) select(entry);
  });
}

const recoveryRecording = document.querySelector(".recovery-recording");
recoveryRecording.addEventListener("toggle", () => {
  if (!recoveryRecording.open) pauseVideos(recoveryRecording);
});
