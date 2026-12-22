import { api } from "./api.js";
import { createPicker } from "./picker.js";

const $ = (id) => document.getElementById(id);

let picker;

async function start() {
  try {
    const config = await api("/api/config");
    document.title = "Upload photos · " + config.name;
    const current = new URL(location.href);
    if (!config.user) {
      const login = new URL("/api/auth/login", current);
      login.searchParams.set("return_to", current.pathname + current.search);
      if (config.requires_reauthentication) login.searchParams.set("renew", "true");
      location.replace(login.href);
      return;
    }
    picker = createPicker(config, updateControls);
    $("loading").hidden = true;
    $("workspace").hidden = false;
    await picker.open();
  } catch {
    $("workspace").hidden = true;
    $("startup-error").hidden = false;
  } finally {
    $("loading").hidden = true;
  }
}

let nextChange;
function updateControls() {
  const now = Date.now();
  const opensAt = picker.updateControls(now);
  clearTimeout(nextChange);
  if (opensAt > now) nextChange = setTimeout(updateControls, Math.min(opensAt - now, 86400000));
}

$("sign-out").onclick = async () => {
  $("sign-out-error").textContent = "";
  $("sign-out").disabled = true;
  try {
    await api("/api/auth/logout", {});
    location.replace("/");
  } catch {
    $("sign-out-error").textContent = "Sign-out failed. Please try again.";
    $("sign-out").disabled = false;
  }
};

start();
