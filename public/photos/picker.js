import { api } from "./api.js";

const $ = (id) => document.getElementById(id);

export function createPicker(config, onChange) {
  let selected = null;
  const eventYear = $("event-year");
  const status = $("events-status");
  const list = $("events");
  const newAlbumPanel = $("new-album-panel");
  const albumName = $("album-name");
  const albumDate = $("album-date");
  const albumYear = $("album-year");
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

  async function open() {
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

    return loadEvents();
  }

  function selectDestination(choice) {
    list.querySelector("[aria-current]")?.removeAttribute("aria-current");
    selected = choice;
    const newAlbum = $("choose-new").checked;
    if (!newAlbum) {
      panel.hidden = true;
      lookup = null;
    }
    $("existing-event-panel").hidden = newAlbum;
    newAlbumPanel.hidden = !newAlbum;
    onChange();
  }

  function showSummary(choice) {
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
      $("search").focus();
    }
  };

  let eventRequest;
  async function loadEvents() {
    selectDestination(null);
    const year = eventYear.valueAsNumber;
    if (eventRequest?.year === year) return;
    list.replaceChildren();
    if (!eventYear.checkValidity()) {
      eventRequest = null;
      status.role = "alert";
      status.textContent = `Enter a year between ${config.founding_year} and ${eventYear.max}.`;
      return;
    }
    const request = { year };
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
      button.onclick = () => {
        showSummary({ ...event, year });
        button.setAttribute("aria-current", "true");
      };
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
    if (list.querySelector('[hidden][aria-current="true"]')) selectDestination(null);
    list.hidden = !list.querySelector(".event:not([hidden])");
    status.textContent = list.hidden ? "No events found." : "";
  }

  eventYear.onchange = () => loadEvents();
  $("search").oninput = $("event-month").onchange = () => {
    if (list.childElementCount) filterEvents();
  };
  $("choose-existing").onchange = () => loadEvents();

  $("choose-new").onchange = editAlbum;
  albumName.oninput = updateDraft;
  albumDate.onchange = () => {
    updateDates();
    editAlbum();
  };
  albumYear.onchange = editAlbum;
  $("year-only").onchange = editAlbum;

  sectionsField.onchange = ({ target }) => {
    for (const input of sectionsField.elements) {
      if (input === target) continue;
      if (target.value === "Whole Group" || input.value === "Whole Group") input.checked = false;
    }
    editAlbum();
  };

  function selectedSections() {
    return Array.from(sectionsField.elements).filter((input) => input.checked).map((input) => input.value);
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
    const date = $("year-only").checked ? null : albumDate.value;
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
    const yearOnly = $("year-only").checked;
    $("start-field").hidden = yearOnly;
    albumDate.disabled = yearOnly;
    $("year-field").hidden = !yearOnly;
    albumYear.disabled = !yearOnly;
    if (config.uploads_enabled && sectionsField.querySelector(":checked") && (yearOnly || albumDate.validity.valid)) {
      findMatches(yearOnly ? albumYear.value : albumDate.value);
    } else {
      panel.hidden = true;
      lookup = null;
      updateDraft();
    }
  }

  function updateDraft() {
    const draft = readAlbum();
    separate.disabled = !draft;
    selectDestination(lookup?.needsChoice ? null : draft);
  }

  separate.onclick = () => {
    const draft = readAlbum();
    if (draft) showSummary(draft);
  };

  async function findMatches(value) {
    if (lookup?.value === value) {
      if (lookup.matches) renderMatches(lookup);
      updateDraft();
      return;
    }

    const request = { value, needsChoice: true };
    lookup = request;
    matchingEvents.replaceChildren();
    separate.hidden = true;
    matchStatus.role = "status";
    matchStatus.textContent = "Checking for existing events...";
    panel.hidden = false;
    updateDraft();
    try {
      const field = $("year-only").checked ? "year" : "day";
      request.matches = (await api(`/api/album-matches?${field}=${value}`)).matches;
    } catch {
      if (lookup !== request) return;
      matchStatus.role = "alert";
      matchStatus.textContent = "Couldn't check for existing events.";
      lookup = null;
      updateDraft();
      return;
    }
    if (lookup !== request) return;
    renderMatches(request);
    updateDraft();
  }

  function renderMatches(request) {
    const sections = selectedSections();
    const wholeGroup = sections.includes("Whole Group");
    matchingEvents.replaceChildren();
    for (const match of request.matches) {
      const shared = match.sections.some((name) => name === "Whole Group" || sections.includes(name));
      if (!wholeGroup && match.sections.length && !shared) continue;
      const start = match.startsAt ? new Date(match.startsAt) : null;
      const button = eventRow(match, start);
      button.onclick = () => {
        if (match.existing) lookup = null;
        showSummary(match);
      };
      matchingEvents.append(button);
    }
    const count = matchingEvents.childElementCount;
    panel.hidden = !count;
    request.needsChoice = count > 0;
    separate.hidden = !request.needsChoice;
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
