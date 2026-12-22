import { api } from "./api.js";
import { createPicker } from "./picker.js";

const $ = (id) => document.getElementById(id);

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
    const picker = createPicker(config);
    const params = current.searchParams;
    if (!params.has("event") && !params.has("album")) {
      $("loading").hidden = true;
      $("workspace").hidden = false;
    }
    await picker.open(params);
    $("workspace").hidden = false;
  } catch {
    $("workspace").hidden = true;
    $("startup-error").hidden = false;
  } finally {
    $("loading").hidden = true;
  }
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
