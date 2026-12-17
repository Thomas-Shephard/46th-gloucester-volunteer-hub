"use strict";
const $ = (id) => document.getElementById(id);

const icons = {
  scoutworks: "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
  upload: "M12 16V3m-5 5 5-5 5 5M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4",
  photos: "M3 5h18v15H3z M3 16l5-5 5 5 3-3 5 5 M16 9h.1",
  form: "M14 3H5v18h14V8z M14 3v5h5 M9 14l2 2 4-5",
  emergency: "M5 17v-5a7 7 0 0 1 14 0v5 M3 17h18v4H3z M12 1v1 M2 5l1.5 1.5 M22 5l-1.5 1.5 M9 12q0-2 2-3",
  shield: "M12 2l9 4v6q0 6-9 10-9-4-9-10V6z M8 12l3 3 5-6",
  risk: "M9 3h6v4H9z M9 5H6a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2h-3 M8 14l3 3 5-6",
  permit: "M20 10a8 8 0 1 1-16 0 8 8 0 1 1 16 0 M8.5 10l2.5 2.5 4.5-5 M8 17l-1 5 5-2 5 2-1-5",
  ideas: "M9 17c0-3-4-4-4-8a7 7 0 0 1 14 0c0 4-4 5-4 8z M10 21h4",
  learning: "M12 6Q7 3 2 5v14q5-2 10 1 5-3 10-1V5q-5-2-10 1v14",
  membership: "M3 5h18v14H3z M14 10h4m-4 4h3 M11 16q0-4-3-4t-3 4 M10 10a2 2 0 1 1-4 0 2 2 0 1 1 4 0",
  calendar: "M3 5h18v16H3z M7 3v4m10-4v4 M3 10h18 M7 14h2m3 0h2m-7 3h2",
  shop: "M4 8h16l1 13H3z M8 10V7a4 4 0 0 1 8 0v3",
  globe: "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M3 12h18 M12 3q-8 9 0 18 8-9 0-18",
  contacts: "M5 3h15v18H5z M3 7h4m-4 5h4m-4 5h4 M15 9a2 2 0 1 1-4 0 2 2 0 1 1 4 0 M10 16q3-6 6 0",
  brand: "M4 20l1-5L17 3l4 4L9 19z M14 6l4 4",
};

function createIcon(icon) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("viewBox", "0 0 24 24");
  const path = document.createElementNS(svg.namespaceURI, "path");
  path.setAttribute("d", icons[icon]);
  svg.append(path);
  return svg;
}

function renderLinks(groups) {
  const nav = $("links");
  for (const [heading, links] of Object.entries(groups)) {
    const section = document.createElement("section");
    const title = document.createElement("h2");
    title.textContent = heading;
    section.append(title);
    for (const [label, url, icon] of links) {
      const link = document.createElement("a");
      link.href = url;
      if (link.origin !== location.origin) {
        link.target = "_blank";
        link.rel = "noopener noreferrer";
      }
      link.append(createIcon(icon), label);
      section.append(link);
    }
    nav.append(section);
  }
}

$("link-search").oninput = (event) => {
  const words = event.target.value.toLowerCase().trim().split(/\s+/);
  let found = false;
  for (const section of document.querySelectorAll(".hub-links section")) {
    const heading = section.querySelector("h2").textContent.toLowerCase();
    let visible = false;
    for (const link of section.querySelectorAll("a")) {
      const text = heading + " " + link.textContent.toLowerCase();
      link.hidden = !words.every((word) => text.includes(word));
      if (!link.hidden) visible = true;
    }
    section.hidden = !visible;
    if (visible) found = true;
  }
  $("no-links").hidden = found;
};

function showLogin(name) {
  const signInError = new URLSearchParams(location.search).get("signin");
  $("login-heading").textContent = name;
  if (signInError === "denied") {
    $("login-error").textContent =
      "This account doesn't have access.\nTry another Google account or ask a group admin to add you as a volunteer.";
  } else if (signInError === "failed") {
    $("login-error").textContent = "We couldn't sign you in with Google.\nPlease try again.";
  } else {
    $("login-description").textContent =
      `Use your ${name} account or the Google account you use for volunteering.`;
  }
  $("login-screen").hidden = false;
}

function showHub(user, links) {
  renderLinks(links);
  $("welcome").textContent = user.given_name ? `Welcome, ${user.given_name}` : "Welcome";
  $("hub").hidden = false;
}

async function start() {
  try {
    const response = await fetch("/api/config");
    if (!response.ok) throw new Error("Configuration unavailable");
    const { name, user, requires_reauthentication: renew } = await response.json();
    if (renew) {
      location.replace("/api/auth/login?renew=true");
      return;
    }

    document.title = "Volunteer Hub · " + name;
    if (!user) return showLogin(name);

    const links = await fetch("/api/links");
    if (links.status === 401) return showLogin(name);
    if (!links.ok) throw new Error("Links unavailable");
    showHub(user, await links.json());
  } catch {
    $("startup-error").hidden = false;
  } finally {
    $("loading").hidden = true;
  }
}

$("sign-out").onclick = async () => {
  $("feedback").textContent = "";
  $("sign-out").disabled = true;
  try {
    const response = await fetch("/api/auth/logout", { method: "POST" });
    if (!response.ok) throw new Error("Sign-out failed");
    location.reload();
  } catch {
    $("feedback").textContent = "Sign-out failed. Please try again.";
    $("sign-out").disabled = false;
  }
};

start();
