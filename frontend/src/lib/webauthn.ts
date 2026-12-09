/**
 * Thin WebAuthn bridge between the server's JSON options and the browser API.
 *
 * The API sends every binary value as unpadded base64url (the `webauthn` Python helpers do this),
 * while `navigator.credentials` needs ArrayBuffers. Responses are converted back to base64url so
 * the server can verify them without a browser-specific encoding.
 */

export interface PasskeyOptions {
  challenge_id: string;
  options: Record<string, unknown>;
}

export interface RegistrationOptions {
  rp: { id?: string; name: string };
  user: { id: string; name: string; displayName: string };
  challenge: string;
  pubKeyCredParams: PublicKeyCredentialParameters[];
  timeout?: number;
  excludeCredentials?: { id: string; type?: PublicKeyCredentialType; transports?: AuthenticatorTransport[] }[];
  authenticatorSelection?: AuthenticatorSelectionCriteria;
  attestation?: AttestationConveyancePreference;
  extensions?: AuthenticationExtensionsClientInputs;
}

export interface AuthenticationOptions {
  challenge: string;
  timeout?: number;
  rpId?: string;
  allowCredentials?: { id: string; type?: PublicKeyCredentialType; transports?: AuthenticatorTransport[] }[];
  userVerification?: UserVerificationRequirement;
  extensions?: AuthenticationExtensionsClientInputs;
}

function toBytes(value: string): Uint8Array<ArrayBuffer> {
  const padded = value + "=".repeat((4 - (value.length % 4)) % 4);
  const binary = atob(padded.replace(/-/g, "+").replace(/_/g, "/"));
  const bytes = new Uint8Array(new ArrayBuffer(binary.length));
  for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
  return bytes;
}

function toBase64url(value: ArrayBuffer | null | undefined): string {
  if (!value) return "";
  const bytes = new Uint8Array(value);
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function descriptor(
  value: { id: string; type?: PublicKeyCredentialType; transports?: AuthenticatorTransport[] },
): PublicKeyCredentialDescriptor {
  return {
    id: toBytes(value.id),
    type: value.type ?? "public-key",
    transports: value.transports,
  };
}

/** A user-facing message that never exposes the raw DOM exception. */
export class PasskeyError extends Error {
  constructor(readonly kind: "cancelled" | "unsupported" | "failed") {
    super(kind);
  }
}

function classify(error: unknown): PasskeyError {
  const name = error instanceof DOMException ? error.name : "";
  if (name === "NotAllowedError" || name === "AbortError") return new PasskeyError("cancelled");
  if (name === "NotSupportedError" || name === "SecurityError") return new PasskeyError("unsupported");
  return new PasskeyError("failed");
}

export function passkeysSupported(): boolean {
  return typeof window !== "undefined" && !!window.PublicKeyCredential && !!navigator.credentials;
}

/** Creates a credential and returns exactly the JSON shape `verify_registration_response` reads. */
export async function createPasskey(options: RegistrationOptions): Promise<Record<string, unknown>> {
  if (!passkeysSupported()) throw new PasskeyError("unsupported");
  const publicKey: PublicKeyCredentialCreationOptions = {
    rp: options.rp,
    user: { ...options.user, id: toBytes(options.user.id) },
    challenge: toBytes(options.challenge),
    pubKeyCredParams: options.pubKeyCredParams,
    timeout: options.timeout,
    excludeCredentials: options.excludeCredentials?.map(descriptor),
    authenticatorSelection: options.authenticatorSelection,
    attestation: options.attestation,
    extensions: options.extensions,
  };
  let credential: Credential | null;
  try {
    credential = await navigator.credentials.create({ publicKey });
  } catch (error) {
    throw classify(error);
  }
  if (!(credential instanceof PublicKeyCredential)) throw new PasskeyError("failed");
  const response = credential.response as AuthenticatorAttestationResponse;
  return {
    id: credential.id,
    rawId: toBase64url(credential.rawId),
    type: credential.type,
    authenticatorAttachment: credential.authenticatorAttachment ?? undefined,
    clientExtensionResults: credential.getClientExtensionResults(),
    response: {
      clientDataJSON: toBase64url(response.clientDataJSON),
      attestationObject: toBase64url(response.attestationObject),
      transports: response.getTransports?.() ?? [],
    },
  };
}

/** Asserts an existing credential for sign-in. */
export async function assertPasskey(options: AuthenticationOptions): Promise<Record<string, unknown>> {
  if (!passkeysSupported()) throw new PasskeyError("unsupported");
  const publicKey: PublicKeyCredentialRequestOptions = {
    challenge: toBytes(options.challenge),
    timeout: options.timeout,
    rpId: options.rpId,
    allowCredentials: options.allowCredentials?.map(descriptor),
    userVerification: options.userVerification,
    extensions: options.extensions,
  };
  let credential: Credential | null;
  try {
    credential = await navigator.credentials.get({ publicKey });
  } catch (error) {
    throw classify(error);
  }
  if (!(credential instanceof PublicKeyCredential)) throw new PasskeyError("failed");
  const response = credential.response as AuthenticatorAssertionResponse;
  return {
    id: credential.id,
    rawId: toBase64url(credential.rawId),
    type: credential.type,
    authenticatorAttachment: credential.authenticatorAttachment ?? undefined,
    clientExtensionResults: credential.getClientExtensionResults(),
    response: {
      clientDataJSON: toBase64url(response.clientDataJSON),
      authenticatorData: toBase64url(response.authenticatorData),
      signature: toBase64url(response.signature),
      userHandle: response.userHandle ? toBase64url(response.userHandle) : null,
    },
  };
}
