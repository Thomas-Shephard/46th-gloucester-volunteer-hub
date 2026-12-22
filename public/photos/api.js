export async function api(path, body) {
  const options = { signal: AbortSignal.timeout(60_000) };
  if (body !== undefined) {
    options.method = "POST";
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(body);
  }

  let response;
  let data;
  try {
    response = await fetch(path, options);
    data = await response.json();
    if (response.ok) return data;
  } catch (cause) {
    if (cause.name === "TimeoutError")
      throw new Error("The request timed out. Please try again.", { cause });
    if (cause instanceof TypeError)
      throw new Error("Check your connection and try again.", { cause });
    if (!(cause instanceof SyntaxError) || !response) throw cause;
  }

  throw new Error(errorMessage(response.status, data?.detail));
}

function errorMessage(status, detail) {
  if (status === 401) return "Sign-in expired. Sign in again in another tab, then retry here.";
  if (typeof detail === "string" && detail) return detail;
  if (status !== 422) return "Something went wrong. Please try again later.";

  const first = detail?.[0];
  if (first?.type === "value_error" && typeof first.msg === "string")
    return first.msg.replace(/^Value error, /, "");
  return "Check your selection and try again.";
}
