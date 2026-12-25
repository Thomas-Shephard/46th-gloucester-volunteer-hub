import { api } from "./api.js";

const $ = (id) => document.getElementById(id);

// Drive album tickets last an hour. Leave time to start the upload.
const REFRESH_AFTER = 55 * 60 * 1000;

export function createPicker(config, onChange) {
  let selected = null;
  const initialUrl = location.href;
  let linkedChoice;
  let lastChoice;
  let expiresAt;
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
  const share = $("share-upload");
  const change = $("change-destination");
  const linkStatus = $("link-status");
  const confirmEvent = $("confirm-event");
  const london = { timeZone: "Europe/London" };
  const dayMonth = { ...london, day: "numeric", month: "long" };
  const dateFormat = new Intl.DateTimeFormat("en-GB", dayMonth);
  const fullDate = new Intl.DateTimeFormat("en-GB", { ...dayMonth, year: "numeric" });
  const londonDate = new Intl.DateTimeFormat("sv-SE", london);
  const now = new Date();
  const today = londonDate.format(now);
  const startFormat = new Intl.DateTimeFormat("en-GB", { ...london, dateStyle: "long", timeStyle: "short" });

  async function open(params) {
    for (const name of config.album_sections) {
      const label = document.createElement("label");
      const input = document.createElement("input");
      input.type = "checkbox";
      input.value = name;
      label.append(input, name);
      sectionsField.append(label);
    }
    albumDate.min = config.founding_year + "-01-01";
    albumDate.max = today;
    eventYear.min = config.founding_year;
    eventYear.max = today.slice(0, 4);
    eventYear.value = eventYear.max;
    for (let year = eventYear.valueAsNumber; year >= config.founding_year; year--) {
      albumYear.add(new Option(year, year));
    }

    const albumId = params.get("album");
    const eventId = params.get("event");
    if (albumId !== null) {
      try {
        await restoreAlbum(albumId);
        return;
      } catch (error) {
        $("notice").textContent = error.message;
      }
    } else if (eventId !== null) {
      $("choose-existing").checked = true;
      eventYear.value = params.get("year") || "";
      if (eventId && eventYear.checkValidity()) return loadEvents(eventId);
      $("notice").textContent = "This upload link isn't available. Choose another event.";
      eventYear.value = eventYear.max;
    }
    showMode();
  }

  async function restoreAlbum(albumId) {
    if (!/^[a-f0-9]{32}$/.test(albumId)) throw new Error("This album link isn't valid. Ask for a new link.");
    const { folder_url, ...album } = await api("/api/album-links/" + albumId);
    $("choose-new").checked = true;
    albumName.value = album.name;
    for (const input of sectionsField.elements) input.checked = album.sections.includes(input.value);
    albumYear.value = album.year;
    albumDate.value = album.date || "";
    yearOnly.checked = !album.date;
    openLink({ album, title: album.name, folder_url });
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

  let startTimer;
  let startsAt;
  let firstDay, lastDay;
  function selectDestination(choice) {
    selected = choice;
    share.hidden = !(choice?.id || (config.uploads_enabled && choice?.album));
    linkStatus.textContent = "";
    startsAt = Date.parse(choice?.startsAt);
    firstDay = choice?.startsAt ? londonDate.format(startsAt) : choice?.album?.date;
    lastDay = choice?.endsAt ? londonDate.format(new Date(choice.endsAt)) : null;
    clearTimeout(startTimer);
    function updateStart() {
      const remaining = startsAt - Date.now();
      $("event-warning").textContent =
        remaining > 0 ? `You can upload photos from ${startFormat.format(startsAt)}.` : "";
      if (remaining > 0) startTimer = setTimeout(updateStart, Math.min(remaining, 86400000));
      onChange();
    }
    updateStart();
  }

  function chooseDestination(choice, request) {
    if (choice.existing && Date.now() >= request.refreshAt) return showChooser();
    if (location.search) history.replaceState(null, "", chooserUrl());
    lastChoice = choice;
    expiresAt = choice.existing ? request.refreshAt : Infinity;
    history.pushState({ view: "event" }, "");
    $("notice").textContent = "";
    showSummary(choice);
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
    change.focus();
  }

  function showChooser() {
    $("destination-summary").hidden = true;
    selectDestination(null);
    $("destination-chooser").hidden = false;
    showMode();
    const field = newAlbumPanel.hidden ? $("search") : albumName;
    field.focus();
  }

  function chooserUrl() {
    const url = new URL(location.href);
    for (const key of ["event", "year", "album"]) url.searchParams.delete(key);
    return url;
  }

  change.onclick = () => {
    if (history.state?.view === "event") return history.back();
    if (selected === linkedChoice) history.pushState(null, "", chooserUrl());
    else history.replaceState(null, "", chooserUrl());
    showChooser();
  };

  function restore(view, hasPendingPhotos) {
    if (view === "batch" && selected) return;
    const choice = view === "linked" ? linkedChoice : view === "event" ? lastChoice : null;
    if (choice === selected) return;
    if (change.disabled) {
      // A batch in progress must stay with its original event, including on Retry.
      if (selected === linkedChoice) history.replaceState({ view: "linked" }, "", initialUrl);
      else history.replaceState(null, "", chooserUrl());
      return;
    }
    if (view === "linked" && !linkedChoice && !hasPendingPhotos) return location.reload();
    if (choice && (choice === linkedChoice || Date.now() < expiresAt)) return showSummary(choice);
    if (view) history.replaceState(null, "", chooserUrl());
    showChooser();
  }

  function openLink(choice) {
    linkedChoice = choice;
    history.replaceState({ view: "linked" }, "");
    showSummary(choice);
  }

  let eventRequest;
  async function loadEvents(linkedId) {
    const year = eventYear.valueAsNumber;
    if (eventRequest?.year === year && Date.now() < eventRequest.refreshAt) {
      if (eventRequest.needsPosition) positionEvents();
      return;
    }
    jumpToday.hidden = true;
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
    request.events = data.events.reverse();
    renderEvents();
    if (linkedId) {
      const event = data.events.find((event) => event.id === linkedId);
      if (event) openLink(event);
      else $("notice").textContent = "This event isn't available. Choose another event.";
    }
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

  const divider = document.createElement("div");
  divider.className = "today";
  divider.textContent = "Today · " + dateFormat.format(now);
  divider.tabIndex = -1;
  const jumpToday = $("jump-today");
  jumpToday.onclick = () => divider.focus();

  function renderEvents() {
    const renderTime = Date.now();
    const { events, year } = eventRequest;
    const month = $("event-month").value;
    divider.hidden = year !== Number(eventYear.max) || (!!month && month !== today.slice(5, 7));
    list.replaceChildren(divider);
    for (const event of events) {
      event.year = year;
      const start = new Date(event.startsAt);
      const date = londonDate.format(start);
      const ongoing = !divider.hidden && date < today && Date.parse(event.endsAt) > renderTime;
      if (month && date.slice(5, 7) !== month && !ongoing) continue;
      const button = eventRow(event, start);
      button.dataset.search = (event.title + " " + (event.sections.join(" ") || "Whole Group")).toLowerCase();
      button.onclick = () => chooseDestination(event, eventRequest);
      list.insertBefore(button, date < today && !ongoing ? divider : null);
    }
    filterEvents();
  }

  function filterEvents() {
    const words = $("search").value.trim().toLowerCase().split(/\s+/);
    for (const button of list.querySelectorAll(".event")) {
      button.hidden = !words.every((word) => button.dataset.search.includes(word));
    }
    list.hidden = !list.querySelector(".event:not([hidden])");
    status.textContent = list.hidden ? "No events found." : "";
    jumpToday.hidden = list.hidden || divider.hidden;
    if (!list.hidden) requestAnimationFrame(positionEvents);
  }

  function positionEvents() {
    if (!eventRequest) return;
    eventRequest.needsPosition = !list.clientHeight;
    if (eventRequest.needsPosition) return;
    list.scrollTop = divider.hidden ? 0 : divider.offsetTop - (list.clientHeight - divider.offsetHeight) / 2;
  }

  eventYear.onchange = () => loadEvents();
  $("event-month").onchange = () => {
    if (eventRequest?.events) renderEvents();
  };
  $("search").oninput = () => {
    if (list.childElementCount) filterEvents();
  };
  $("choose-existing").onchange = showMode;
  $("choose-new").onchange = showMode;
  albumName.oninput = updateDraft;
  albumDate.onchange = editAlbum;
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
    if (matchingEvents.contains(relatedTarget)) return;
    const field = target.closest("#album-sections, #album-name, #album-date");
    if (!field || field.contains(relatedTarget) || touched.has(field)) return;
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
      field.ariaInvalid = String(field === invalid);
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
    const pending = lookup && !lookup.matches;
    const hasMatches = !panel.hidden && matchingEvents.childElementCount > 0;
    confirmEvent.textContent = hasMatches ? "Create a separate event" : "Confirm event";
    confirmEvent.disabled = !readAlbum() || pending;
  }

  confirmEvent.onclick = () => {
    const draft = readAlbum();
    if (draft) chooseDestination(draft);
  };

  async function findMatches(query) {
    const request = { query, refreshAt: Date.now() + REFRESH_AFTER };
    lookup = request;
    matchingEvents.replaceChildren();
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
      button.onclick = () => chooseDestination(match, lookup);
      matchingEvents.append(button);
    }
    panel.hidden = !matchingEvents.childElementCount;
    matchStatus.textContent = "Select an existing event";
  }

  share.onclick = async () => {
    if (share.ariaDisabled === "true") return;
    const destination = selected;
    const url = new URL("/photos/", location.origin);
    share.ariaDisabled = "true";
    linkStatus.role = "status";
    linkStatus.textContent = "";
    try {
      const { album, id, year } = destination;
      const params = album
        ? { album: (await api("/api/album-links", album)).id }
        : { event: id, year };
      if (selected !== destination) return;
      url.search = new URLSearchParams(params);
      await shareLink(url.href, destination);
    } catch (error) {
      if (selected === destination) {
        linkStatus.role = "alert";
        linkStatus.textContent = error.message;
      }
    } finally {
      share.ariaDisabled = "false";
    }
  };

  async function shareLink(url, destination) {
    if (navigator.share) {
      try {
        await navigator.share({ title: "Upload photos", url });
        return;
      } catch (error) {
        if (error.name === "AbortError") return;
      }
    }
    if (selected !== destination) return;
    try {
      await navigator.clipboard.writeText(url);
      if (selected === destination) linkStatus.textContent = "Link copied";
    } catch {
      if (selected === destination) window.prompt("Copy this upload link", url);
    }
  }

  return {
    open,
    restore,
    setFolder(url) {
      if (selected.folder_url === url) return;
      selected.folder_url = url;
      eventRequest = null;
      lookup = null;
    },
    outsideEvent(day) {
      if (!day || !selected) return false;
      if (!firstDay) return Number(day.slice(0, 4)) !== (selected.album ?? selected).year;
      return day < firstDay || (lastDay !== null && day > lastDay);
    },
    get future() { return startsAt > Date.now(); },
    get selected() { return selected; },
  };
}
