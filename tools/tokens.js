import { createLocalJWKSet, errors, importPKCS8, jwtVerify, SignJWT } from "jose";

const encoder = new TextEncoder();

export function sign(claims, secret) {
  return new SignJWT(claims).setProtectedHeader({ alg: "HS256", typ: "JWT" }).sign(encoder.encode(secret));
}

export async function verify(token, secret, issuer, requiredClaims) {
  const { payload } = await jwtVerify(token, encoder.encode(secret), {
    algorithms: ["HS256"],
    issuer: issuer ?? undefined,
  });
  if (requiredClaims.some(name => payload[name] == null)) return;
  if (payload.sub !== undefined && typeof payload.sub !== "string") return;
  if (payload.aud != null || payload.iat > Math.floor(Date.now() / 1000)) return;
  return payload;
}

export async function assertion(claims, pem) {
  const key = await importPKCS8(pem, "RS256");
  return new SignJWT(claims).setProtectedHeader({ alg: "RS256", typ: "JWT" }).sign(key);
}

export async function identity(token, keys, audience) {
  const clockTolerance = 60;
  try {
    const { payload, protectedHeader } = await jwtVerify(token, createLocalJWKSet(keys), {
      algorithms: ["RS256"],
      issuer: ["https://accounts.google.com", "accounts.google.com"],
      audience,
      requiredClaims: ["exp", "iat", "sub"],
      clockTolerance,
    });
    if (typeof protectedHeader.kid !== "string" || !protectedHeader.kid) {
      throw new errors.JWTInvalid("Missing signing key ID");
    }
    if (payload.iat > Math.floor(Date.now() / 1000) + clockTolerance) {
      throw new errors.JWTInvalid("Future issue time");
    }
    return payload;
  } catch (error) {
    if (error instanceof errors.JWKSNoMatchingKey) return;
    throw error;
  }
}
