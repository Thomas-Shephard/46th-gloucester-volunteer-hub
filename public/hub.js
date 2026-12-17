"use strict";
const $ = (id) => document.getElementById(id);
const icons = {
  scoutworks: "M5 5h14v16H5z M9 3h6v4H9z M9 12h6m-6 4h4",
  upload: "M12 16V3m-5 5 5-5 5 5M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4",
  photos: "M3 5h18v15H3z M3 16l5-5 5 5 3-3 5 5 M16 9h.1",
  form: "M14 3H5v18h14V8z M14 3v5h5 M9 14l2 2 4-5",
  emergency: "M4 4h16v16H4z M12 8v8 M8 12h8",
  shield: "M12 2l9 4v6q0 6-9 10-9-4-9-10V6z M8 12l3 3 5-6",
  risk: "M5 5h14v16H5z M9 3h6v4H9z M8 14l3 3 5-6",
  permit: "M4 3h16v14H4z M8 21l4-4 4 4 M8 10l3 3 5-6",
  ideas: "M9 17c0-3-4-4-4-8a7 7 0 0 1 14 0c0 4-4 5-4 8z M10 21h4",
  learning: "M12 6Q7 3 2 5v14q5-2 10 1 5-3 10-1V5q-5-2-10 1v14",
  membership: "M3 5h18v14H3z M14 10h4m-4 4h3 M11 16q0-4-3-4t-3 4 M10 10a2 2 0 1 1-4 0 2 2 0 1 1 4 0",
  training: "M2 9l10-5 10 5-10 5z M6 11v6q6 5 12 0v-6 M22 9v7",
  calendar: "M3 5h18v16H3z M7 3v4m10-4v4 M3 10h18 M7 14h2m3 0h2m-7 3h2",
  tent: "M3 20 14 3 M21 20 10 3 M2 20h20 M9 20l3-6 3 6",
  shop: "M4 8h16l1 13H3z M8 10V7a4 4 0 0 1 8 0v3",
  globe: "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M3 12h18 M12 3q-8 9 0 18 8-9 0-18",
  contacts: "M5 3h15v18H5z M3 7h4m-4 5h4m-4 5h4 M15 9a2 2 0 1 1-4 0 2 2 0 1 1 4 0 M10 16q3-6 6 0",
  brand: "M4 20l1-5L17 3l4 4L9 19z M14 6l4 4",
};

function renderLinks(groups) {
  const nav = $("links");
  nav.replaceChildren();
  for (const [heading, links] of Object.entries(groups)) {
    const section = document.createElement("section");
    const title = document.createElement("h2");
    title.textContent = heading;
    section.setAttribute("aria-label", heading);
    section.append(title);
    for (const [label, url, icon] of links) {
      const link = document.createElement("a");
      link.href = url;
      if (url !== "/photos/") {
        link.target = "_blank";
        link.rel = "noopener noreferrer";
      }
      const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      svg.setAttribute("aria-hidden", "true");
      svg.setAttribute("viewBox", "0 0 24 24");
      const path = document.createElementNS(svg.namespaceURI, "path");
      path.setAttribute("d", icons[icon] || icons.globe);
      svg.append(path);
      link.append(svg, label);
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
async function start() {
  try {
    const response = await fetch("/api/config?hub=true");
    if (!response.ok) throw new Error("Configuration unavailable");
    const config = await response.json();
    if (config.recheck) {
      location.replace("/api/auth/login?renew=true");
      return;
    }
    document.title = "Volunteer hub · " + config.short_name;
    $("login-heading").textContent = config.name;
    $("login-description").textContent =
      `Use your ${config.short_name} account or the Google account you use for volunteering.`;
    if (config.user) renderLinks(config.links);
    $("login-screen").hidden = !!config.user;
    $("hub").hidden = !config.user;
    $("sign-in").hidden = !config.login_enabled;
    if (!config.login_enabled)
      $("login-description").textContent = "Sign-in is unavailable. Please try again later.";
    else if (location.search === "?signin=denied") {
      $("login-description").textContent =
        "We don’t recognise this account. Try another Google account or ask a group admin to add you as a volunteer.";
    } else if (location.search === "?signin=failed") {
      $("login-description").textContent = "We couldn’t sign you in. Please try again.";
    }
    $("welcome").textContent = config.user?.given_name ? `Welcome, ${config.user.given_name}` : "Welcome";
  } catch {
    $("feedback").textContent = "Could not open the hub. Reload the page to try again.";
  }
}
$("sign-out").onclick = async () => {
  $("sign-out").disabled = true;
  try {
    const response = await fetch("/api/auth/logout", { method: "POST" });
    if (!response.ok) throw new Error("Sign-out failed");
    location.reload();
  } catch {
    $("feedback").textContent = "Could not sign out. Please try again.";
    $("sign-out").disabled = false;
  }
};
start();
