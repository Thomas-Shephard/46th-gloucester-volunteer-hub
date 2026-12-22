import { api } from "./api.js";

const $ = (id) => document.getElementById(id);

// Drive album tickets last an hour. Leave time to start the upload.
const REFRESH_AFTER = 55 * 60 * 1000;

export function createPicker(config, onChange) {
  let selected = null;
  const eventYear = $("event-year");
  const status = $("events-status");
  const list = $("events");
  const newAlbumPanel = $("new-album-panel");
  const albumName = $("album-name");
  const albumDate = $("album-date");
  const albumYear = $("album-year");
  const yearOnly = $("year-only");
  const sectionsField = $("album-sections");
  const panel = $("album-matches");
  const matchStatus = $("match-status");
  const matchingEvents = $("matching-events");
  const separate = $("separate-event");
  const london = { timeZone: "Europe/London" };
  const londonDay = new Intl.DateTimeFormat("sv-SE", london);
  const shortDate = { ...london, day: "numeric", month: "short" };
  const dateFormat = new Intl.DateTimeFormat("en-GB", shortDate);
  const fullDate = new Intl.DateTimeFormat("en-GB", { ...shortDate, year: "numeric" });
  const monthFormat = new Intl.DateTimeFormat("en-GB", { ...london, month: "2-digit" });
  const startFormat = new Intl.DateTimeFormat("en-GB", { ...london, dateStyle: "long", timeStyle: "short" });

  function updateDates() {
    albumDate.max = londonDay.format();
    const year = Number(albumDate.max.slice(0, 4));
    if (Number(eventYear.max) === year) return;
    eventYear.max = year;
    const previous = albumYear.value || year;
    albumYear.replaceChildren();
    for (let y = year; y >= config.founding_year; y--) albumYear.add(new Option(y, y));
    albumYear.value = previous;
  }

  function open() {
    for (const name of config.album_sections) {
      const label = document.createElement("label");
      const input = document.createElement("input");
      input.type = "checkbox";
      input.value = name;
      label.append(input, name);
      sectionsField.append(label);
    }
    albumDate.min = config.founding_year + "-01-01";
    eventYear.min = config.founding_year;
    updateDates();
    eventYear.value = eventYear.max;
    $("destination-chooser").addEventListener("focusin", updateDates);

    return showMode();
  }

  function showMode() {
    const newAlbum = $("choose-new").checked;
    $("existing-event-panel").hidden = newAlbum;
    newAlbumPanel.hidden = !newAlbum;
    if (newAlbum) return editAlbum();
    lookup = null;
    panel.hidden = true;
    return loadEvents();
  }

  function selectDestination(choice) {
    selected = choice;
    onChange();
  }

  function showSummary(choice, request) {
    if (choice.existing && Date.now() >= request.refreshAt) return showMode();
    touched.clear();
    selectDestination(choice);
    $("destination-summary").hidden = false;
    $("destination-chooser").hidden = true;
    $("destination-title").textContent = choice.title;
    const { album, startsAt, endsAt } = choice;
    const names = (album ?? choice).sections.join(" · ");
    let when = album?.year ?? choice.year;
    if (album?.date || startsAt) {
      const start = new Date(album?.date || startsAt);
      const end = new Date(endsAt);
      when = end > start ? fullDate.formatRange(start, end) : fullDate.format(start);
    }
    $("destination-details").textContent = (names || "Whole Group") + " · " + when;
    $("change-destination").focus();
  }

  $("change-destination").onclick = () => {
    $("destination-summary").hidden = true;
    $("destination-chooser").hidden = false;
    if ($("choose-new").checked) {
      editAlbum();
      albumName.focus();
    } else {
      loadEvents();
      $("search").focus();
    }
  };

  let eventRequest;
  async function loadEvents() {
    selectDestination(null);
    const year = eventYear.valueAsNumber;
    if (eventRequest?.year === year && Date.now() < eventRequest.refreshAt) return;
    list.replaceChildren();
    if (!eventYear.checkValidity()) {
      eventRequest = null;
      status.role = "alert";
      status.textContent = `Enter a year between ${config.founding_year} and ${eventYear.max}.`;
      return;
    }
    const request = { year, refreshAt: Date.now() + REFRESH_AFTER };
    eventRequest = request;
    status.role = "status";
    status.textContent = "Loading events...";
    let data;
    try {
      data = await api("/api/events?year=" + year);
    } catch (error) {
      if (request !== eventRequest) return;
      eventRequest = null;
      status.role = "alert";
      status.textContent = error.message;
      return;
    }
    if (request !== eventRequest) return;
    renderEvents(data.events, year);
  }

  function eventRow(event, start) {
    const end = new Date(event.endsAt);
    let sections = event.sections.join(" · ") || "Whole Group";
    const button = $("event-row").content.firstElementChild.cloneNode(true);
    button.querySelector("strong").textContent = event.title;
    if (start) {
      const parts = dateFormat.formatToParts(start);
      button.querySelector(".event-date span").textContent = parts.find((p) => p.type === "day").value;
      button.querySelector(".event-date small").textContent = parts.find((p) => p.type === "month").value;
      if (end > start && dateFormat.format(start) !== dateFormat.format(end))
        sections += " · " + dateFormat.formatRange(start, end);
    } else {
      button.querySelector(".event-date").remove();
    }
    button.querySelector(".event-info small").textContent = sections;
    return button;
  }

  function renderEvents(events, year) {
    for (const event of events) {
      const start = new Date(event.startsAt);
      const button = eventRow(event, start);
      button.dataset.month = monthFormat.format(start);
      button.dataset.search = (event.title + " " + (event.sections.join(" ") || "Whole Group")).toLowerCase();
      button.onclick = () => showSummary({ ...event, year }, eventRequest);
      list.append(button);
    }
    filterEvents();
  }

  function filterEvents() {
    const query = $("search").value.trim().toLowerCase();
    const month = $("event-month").value;
    for (const button of list.children) {
      button.hidden = (!!month && button.dataset.month !== month) || !button.dataset.search.includes(query);
    }
    list.hidden = !list.querySelector(".event:not([hidden])");
    status.textContent = list.hidden ? "No events found." : "";
  }

  eventYear.onchange = loadEvents;
  $("search").oninput = $("event-month").onchange = () => {
    if (list.childElementCount) filterEvents();
  };
  $("choose-existing").onchange = showMode;
  $("choose-new").onchange = showMode;
  albumName.oninput = updateDraft;
  albumDate.onchange = () => {
    updateDates();
    editAlbum();
  };
  albumYear.onchange = editAlbum;
  yearOnly.onchange = editAlbum;

  sectionsField.onchange = ({ target }) => {
    for (const input of sectionsField.elements) {
      if (input === target) continue;
      if (target.value === "Whole Group" || input.value === "Whole Group") input.checked = false;
    }
    editAlbum();
  };

  function selectedSections() {
    return Array.from(sectionsField.querySelectorAll(":checked"), input => input.value);
  }

  const touched = new Set();
  newAlbumPanel.addEventListener("focusout", ({ target, relatedTarget }) => {
    if (target.matches("button") || matchingEvents.contains(relatedTarget)) return;
    const field = target.closest("#album-sections") ?? target;
    if (field.contains(relatedTarget) || touched.has(field)) return;
    touched.add(field);
    readAlbum();
  });

  function readAlbum() {
    const sections = selectedSections();
    const name = albumName.value.trim();
    const date = yearOnly.checked ? null : albumDate.value;
    if (!name && touched.has(albumName)) return albumError(albumName, "Enter an event name.");
    if (/[\x00-\x1f/\\:*?"<>|]/.test(name) || name.endsWith("."))
      return albumError(albumName, "Remove special characters or the final full stop from the album name.");
    if (date === null && /^\d{4}-\d{2}-\d{2} /.test(name))
      return albumError(albumName, "Leave the date out of the event name.");
    if (!sections.length && touched.has(sectionsField)) return albumError(sectionsField, "Choose a section.");
    if (date === "" && touched.has(albumDate)) return albumError(albumDate, "Enter the start date.");
    if (date && !albumDate.validity.valid) return albumError(albumDate, albumDate.validationMessage);
    albumError();
    if (!name || !sections.length || date === "") return null;
    const year = date ? Number(date.slice(0, 4)) : Number(albumYear.value);
    return { album: { name, sections, year, date }, title: name };
  }

  function albumError(invalid, message = "") {
    for (const field of [albumName, sectionsField, albumDate]) {
      const hint = $(field.id + "-hint");
      const ids = [hint?.id, field === invalid && "album-error"].filter(Boolean);
      field.setAttribute("aria-invalid", String(field === invalid));
      if (ids.length) field.setAttribute("aria-describedby", ids.join(" "));
      else field.removeAttribute("aria-describedby");
    }
    if ($("album-error").textContent !== message) $("album-error").textContent = message;
    return null;
  }

  let lookup;
  function editAlbum() {
    const byYear = yearOnly.checked;
    $("start-field").hidden = byYear;
    albumDate.disabled = byYear;
    $("year-field").hidden = !byYear;
    albumYear.disabled = !byYear;

    const hasSection = sectionsField.querySelector(":checked");
    if (!config.uploads_enabled || !hasSection || (!byYear && !albumDate.validity.valid)) {
      lookup = null;
      panel.hidden = true;
      updateDraft();
      return;
    }
    const query = byYear ? "year=" + albumYear.value : "day=" + albumDate.value;
    if (lookup?.query === query && Date.now() < lookup.refreshAt) {
      if (lookup.matches) renderMatches(lookup.matches);
      updateDraft();
      return;
    }
    return findMatches(query);
  }

  function updateDraft() {
    const draft = readAlbum();
    separate.disabled = !draft;
    const awaitingChoice = lookup && !panel.hidden;
    selectDestination(awaitingChoice ? null : draft);
  }

  separate.onclick = () => {
    const draft = readAlbum();
    if (draft) showSummary(draft);
  };

  async function findMatches(query) {
    const request = { query, refreshAt: Date.now() + REFRESH_AFTER };
    lookup = request;
    matchingEvents.replaceChildren();
    separate.hidden = true;
    matchStatus.role = "status";
    matchStatus.textContent = "Checking for existing events...";
    panel.hidden = false;
    updateDraft();
    try {
      request.matches = (await api("/api/album-matches?" + query)).matches;
    } catch (error) {
      if (lookup !== request) return;
      matchStatus.role = "alert";
      matchStatus.textContent = error.message;
      lookup = null;
      updateDraft();
      return;
    }
    if (lookup !== request) return;
    renderMatches(request.matches);
    updateDraft();
  }

  function renderMatches(matches) {
    const sections = selectedSections();
    const wholeGroup = sections.includes("Whole Group");
    matchingEvents.replaceChildren();
    for (const match of matches) {
      const shared = match.sections.some((name) => name === "Whole Group" || sections.includes(name));
      if (!wholeGroup && match.sections.length && !shared) continue;
      const button = eventRow(match, match.startsAt ? new Date(match.startsAt) : null);
      button.onclick = () => showSummary(match, lookup);
      matchingEvents.append(button);
    }
    const count = matchingEvents.childElementCount;
    panel.hidden = !count;
    separate.hidden = !count;
    matchStatus.textContent = count === 1 ? "Is this your event?" : "Is one of these your event?";
  }

  function updateControls(now) {
    const start = Date.parse(selected?.startsAt);
    const warning = start > now ? `You can upload photos from ${startFormat.format(start)}.` : "";
    if ($("event-warning").textContent !== warning) $("event-warning").textContent = warning;
    return start > now ? start : null;
  }

  return {
    open, updateControls,
    get selected() { return selected; },
  };
}
