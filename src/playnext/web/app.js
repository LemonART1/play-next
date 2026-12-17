import { api, createI18n, el, toast, confirmDialog } from "./ui.js";
import { STRINGS } from "./strings.js";

const i18n = await createI18n(STRINGS);
const { t } = i18n;
const token = new URLSearchParams(location.search).get("t") ?? "";
const fmt = (n) => new Intl.NumberFormat(i18n.lang === "ru" ? "ru-RU" : "en-US").format(Math.round(n));
const mediaUrl = (id) => `/media/${id}?t=${token}`;

let viewData = null;
let filters = {
  mode: "any", genres: [], not_played_only: false,
  started_max_hours: 0, newer_than_years: 0,
  controller_only: false, hide_played_over_hours: 0,
};
let profileInput = "";
let keyInput = "";
let showAddForm = false;
let pollTimer = null;

function errorText(error) {
  const code = String(error?.message ?? "");
  const text = t(code);
  return text === code ? t("job_failed") : text;
}

async function refresh(extra = {}) {
  viewData = await api("view", { filters: { ...filters, lang: i18n.lang }, ...extra });
  render();
  schedulePoll();
}

function schedulePoll() {
  clearTimeout(pollTimer);
  const job = viewData?.job;
  const loadingDetails = viewData && viewData.stats.details_loaded < viewData.stats.details_total;
  if ((job && !job.done) || loadingDetails) {
    pollTimer = setTimeout(() => refresh().catch(() => {}), viewData?.is_demo ? 60000 : 1500);
  }
}

function randomSeed() {
  return Math.floor(Math.random() * 2 ** 31);
}

async function pick(exclude) {
  await refresh({ seed: randomSeed(), exclude: exclude ?? null });
}

async function addProfile() {
  const input = document.querySelector("#profile-input")?.value ?? profileInput;
  if (!input.trim()) return;
  try {
    await api("add_profile", { input: input.trim() });
    profileInput = "";
    showAddForm = false;
    await refresh();
  } catch (error) {
    toast(errorText(error), true);
  }
}

async function forgetProfile(id) {
  const ok = await confirmDialog(t("forget_confirm_title"), t("forget_confirm_text"), t("delete"), t("cancel"));
  if (!ok) return;
  await api("remove_profile", { id }).catch((e) => toast(errorText(e), true));
  await refresh();
}

async function saveKey() {
  const key = document.querySelector("#api-key")?.value ?? keyInput;
  try {
    await api("set_api_key", { key });
    keyInput = "";
    toast(t("key_saved"));
    await refresh();
  } catch (error) {
    toast(errorText(error), true);
  }
}

function renderSidebar() {
  const profiles = viewData?.profiles ?? [];
  const rows = profiles.map((profile) => {
    const active = profile.id === viewData.active;
    return el("div", { class: "profile-row" },
      el("button", {
        class: "nav" + (active ? " on" : ""),
        onclick: async () => {
          await api("select_profile", { id: profile.id }).catch((e) => toast(errorText(e), true));
          await refresh();
        },
      }, profile.label),
      el("button", {
        class: "btn ghost forget",
        title: t("forget_profile"),
        onclick: () => forgetProfile(profile.id),
      }, "x"));
  });
  const addForm = showAddForm || profiles.length === 0
    ? el("div", { class: "side-form" },
        el("label", { class: "field" },
          el("input", {
            type: "text", id: "profile-input", class: "profile-input",
            placeholder: t("profile_ph"), value: profileInput,
            oninput: (e) => { profileInput = e.target.value; },
            onkeydown: (e) => { if (e.key === "Enter") addProfile(); },
          })),
        el("p", { class: "hint" }, t("profile_hint")),
        el("button", { class: "btn primary", onclick: addProfile }, t("add_profile")))
    : null;
  return el("aside", { class: "side" },
    el("div", { class: "brand" }, el("i", {}, "P"), t("app_title")),
    el("div", { class: "side-title" }, t("profiles")),
    el("div", { class: "side-list" }, rows, addForm ?? ""),
    profiles.length
      ? el("button", { class: "btn ghost", onclick: () => { showAddForm = !showAddForm; render(); } }, t("add_profile"))
      : "",
    el("label", { class: "field side-form" },
      el("span", {}, t("api_key_label")),
      el("input", {
        type: "password", id: "api-key", placeholder: t("api_key_ph"),
        value: keyInput, autocomplete: "off",
        oninput: (e) => { keyInput = e.target.value; },
        onkeydown: (e) => { if (e.key === "Enter") saveKey(); },
      })),
    el("div", { class: "row side-form" },
      el("button", { class: "btn", onclick: saveKey }, t("save_key")),
      viewData?.has_key
        ? el("button", {
            class: "btn ghost",
            onclick: async () => { await api("clear_api_key", {}); await refresh(); },
          }, t("clear_key"))
        : ""),
    el("span", { class: "badge key-badge" + (viewData?.has_key ? " ok" : "") }, viewData?.has_key ? t("key_saved") : t("key_none")),
    i18n.switcher(async () => { await refresh(); }),
    el("div", { class: "promo" },
      el("small", {}, t("promo_title")),
      el("a", { href: "https://modvault.space", target: "_blank", rel: "noopener" },
        el("b", {}, "ModVault"), el("span", {}, t("promo_modvault"))),
      el("a", { href: "https://vault3d.app", target: "_blank", rel: "noopener" },
        el("b", {}, "Vault 3D"), el("span", {}, t("promo_vault")))));
}

function stepsCard() {
  return el("section", { class: "card steps-card" },
    el("h2", {}, t("steps_title")),
    el("p", {}, t("steps_intro")),
    el("ol", {},
      el("li", {}, t("step1")), el("li", {}, t("step2")), el("li", {}, t("step3"))),
    el("button", {
      class: "btn primary",
      onclick: async () => {
        if (viewData.active) await api("select_profile", { id: viewData.active }).catch(() => {});
        await refresh();
      },
    }, t("steps_retry")));
}

function selectedCard() {
  const game = viewData.selected;
  if (!game) {
    return el("section", { class: "card" }, el("p", {}, t("no_selected")));
  }
  const meta = [
    t("meta_line", { hours: fmt(game.hours) }),
    game.year ? t("year_label", { year: game.year }) : "",
    game.metacritic ? t("metacritic_label", { score: game.metacritic }) : "",
    game.recommendations ? t("recs_label", { count: fmt(game.recommendations) }) : "",
    t("score_label", { score: game.score }),
  ].filter(Boolean).join(" · ");
  const reasons = game.reasons.map((reason) => el("li", {}, t(reason.code, reason.vars)));
  return el("section", { class: "card" },
    el("div", { class: "pick-card" },
      el("img", { class: "pick-cover", src: mediaUrl(game.cover), alt: game.name }),
      el("div", {},
        el("div", { class: "pick-title" }, game.name),
        el("p", { class: "pick-meta" }, meta),
        game.genres.length ? el("p", { class: "pick-meta" }, game.genres.join(", ")) : "",
        game.description ? el("p", { class: "pick-desc" }, game.description) : "",
        el("h2", {}, t("why")),
        el("ul", { class: "why-list" }, reasons),
        el("div", { class: "pick-actions" },
          el("button", {
            class: "btn primary big",
            onclick: async () => {
              try {
                await api("play", { appid: game.appid });
                toast(t("playing"));
              } catch (error) { toast(errorText(error), true); }
            },
          }, t("play")),
          el("button", { class: "btn", onclick: () => pick(game.appid) }, t("another")),
          el("button", {
            class: "btn", onclick: async () => {
              await api("snooze", { appid: game.appid });
              toast(t("snoozed_toast"));
              await refresh();
            },
          }, t("not_today")),
          el("button", {
            class: "btn danger", onclick: async () => {
              await api("finish", { appid: game.appid });
              toast(t("finished_toast"));
              await refresh();
            },
          }, t("finished"))))));
}

function filtersCard() {
  const modes = ["any", "solo", "coop", "split", "online"];
  const genreChips = (viewData.genres ?? []).map((genre) => el("button", {
    class: "chip" + (filters.genres.includes(genre) ? " on" : ""),
    onclick: () => {
      filters.genres = filters.genres.includes(genre)
        ? filters.genres.filter((g) => g !== genre)
        : [...filters.genres, genre];
      refresh({ seed: randomSeed() });
    },
  }, genre));
  const numField = (label, key) => el("label", { class: "field" },
    el("span", {}, label),
    el("input", {
      type: "number", min: "0", value: String(filters[key] ?? 0),
      onchange: (e) => { filters[key] = Number(e.target.value) || 0; refresh(); },
    }));
  const checkField = (label, key) => el("label", { class: "field check" },
    el("input", {
      type: "checkbox", checked: filters[key] || null,
      onchange: (e) => { filters[key] = e.target.checked; refresh(); },
    }), label);
  return el("section", { class: "card" },
    el("div", { class: "row" },
      el("h2", {}, t("filters")),
      el("button", { class: "btn primary", onclick: () => pick(null) }, t("pick_me"))),
    el("label", { class: "field" }, el("span", {}, t("label_mode"))),
    el("div", { class: "chips" }, modes.map((mode) => el("button", {
      class: "chip" + (filters.mode === mode ? " on" : ""),
      onclick: () => { filters.mode = mode; refresh({ seed: randomSeed() }); },
    }, t(`mode_${mode}`)))),
    el("label", { class: "field" }, el("span", {}, t("label_genres"))),
    el("div", { class: "chips" }, genreChips),
    el("div", { class: "filters-grid" },
      checkField(t("not_played_only"), "not_played_only"),
      checkField(t("controller_only"), "controller_only"),
      numField(t("started_max"), "started_max_hours"),
      numField(t("newer_years"), "newer_than_years"),
      numField(t("hide_over"), "hide_played_over_hours")));
}

function gridSection() {
  const cards = (viewData.grid ?? []).map((game) => el("button", {
    class: "game-card",
    onclick: () => refresh({ force: game.appid }),
  },
    el("img", { src: mediaUrl(game.cover), alt: "", loading: "lazy" }),
    el("span", { class: "gname", title: game.name }, game.name),
    el("span", { class: "gmeta" },
      [t("meta_line", { hours: fmt(game.hours) }), game.year ?? "", game.genres[0] ?? ""].filter(Boolean).join(" · "))));
  return el("section", {},
    el("h2", { style: "margin:4px 0 10px" }, `${t("grid_title")} (${viewData.filtered_count ?? 0})`),
    el("div", { class: "grid-games" }, cards));
}

function render() {
  document.title = t("app_title");
  const stats = viewData?.stats ?? { total: 0, never_played: 0, total_hours: 0, details_loaded: 0, details_total: 0 };
  const head = el("header", { class: "head" },
    el("div", {},
      el("h1", {}, t("app_title")),
      el("p", {}, viewData?.is_demo ? t("demo_badge") : "")),
    el("div", { class: "row" },
      el("button", { class: "btn primary big", onclick: () => pick(null), disabled: !viewData?.selected || null }, t("pick_me"))));
  const statRow = el("div", { class: "stats" },
    el("div", { class: "stat" }, el("b", {}, fmt(stats.total)), el("span", {}, t("stat_library"))),
    el("div", { class: "stat" }, el("b", { style: "color:var(--accent)" }, fmt(stats.never_played)), el("span", {}, t("stat_never"))),
    el("div", { class: "stat" }, el("b", {}, fmt(stats.total_hours)), el("span", {}, t("stat_hours"))),
    el("div", { class: "stat" },
      el("b", {}, `${fmt(stats.details_loaded)}/${fmt(stats.details_total)}`),
      el("span", {}, t("details_loaded_label"))));
  let body;
  if (!viewData) {
    body = el("div", { class: "empty" }, el("b", {}, t("empty_title")), el("p", {}, t("empty_text")));
  } else if (!viewData.profiles?.length) {
    body = el("div", { class: "empty" },
      el("b", {}, t("empty_title")),
      el("p", {}, t("empty_text")),
      el("button", {
        class: "btn primary big",
        onclick: () => {
          showAddForm = true;
          render();
          document.querySelector("#profile-input")?.focus();
        },
      }, t("empty_button")));
  } else if (viewData.load_error === "library_private" || viewData.load_error === "library_needs_key") {
    body = el("div", {}, stepsCard(), filtersCard());
  } else if (!stats.total && !viewData.job?.running) {
    body = el("div", { class: "empty" },
      el("b", {}, t("empty_title")),
      el("p", {}, t("details_loading", { loaded: 0, total: 0 })),
      el("button", { class: "btn primary big", onclick: refresh }, t("steps_retry")));
  } else {
    body = el("div", {}, selectedCard(), filtersCard(), gridSection());
  }
  const app = el("div", { class: "app" },
    renderSidebar(),
    el("main", { class: "main" }, head, el("div", { class: "content" }, statRow, body)));
  document.querySelector("#root").replaceChildren(app);
}

await refresh();
