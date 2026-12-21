// SPDX-License-Identifier: Apache-2.0
/**
 * Offline verification of capsule manifest signatures (Master §11.2, TH-12; contracts 0.11). Mirrors
 * `bugclone_sdk.signing`.
 *
 * A deployment signs each capsule manifest with an Ed25519 key and publishes the public half at
 * `GET /capsules/signing-key` (`SigningKeyOut`). The signed message is the UTF-8 text of the manifest
 * hash, `sha256:<hex>` over the canonical JSON (sorted keys, `,`/`:` separators, UTF-8, no NaN) of the
 * manifest **without** its `signature` field, exactly as `bugclone_domain.canonical.canonical_json`
 * writes it. Fetch the key once, keep it, and verify `.bcz` files or API manifests later, offline.
 *
 * The hash is recomputed from the manifest JSON text as received: number literals keep the form Python
 * gives them (`1.0` stays a float, `1e-05` keeps its exponent), so a manifest with fields this client does
 * not know still verifies. A manifest passed as an already-parsed JavaScript object has lost that
 * distinction (`JSON.parse("1.0") === 1`): its integral numbers are hashed as integers, so pass the raw
 * text (or a path) when the manifest may carry floats.
 *
 * A valid signature proves **who** signed the manifest, not that its claims are true: file integrity is
 * checked separately (`bugclone capsule verify`), and verdicts come only from the deterministic oracle.
 *
 * Ed25519 runs on WebCrypto (`globalThis.crypto.subtle`, Node.js 22+ and current browsers); without it
 * every check throws `SignatureVerificationUnavailableError` (never a silent "valid"). Reading a path
 * (`.bcz`, capsule folder or `manifest.json`) needs Node.js.
 */
import { BugCloneError, ValidationFailedError, isRecord } from "./errors.js";
import type { CapsuleManifestOut, ErrorCode, SigningKeyOut } from "./types.js";

/** A `manifest.json` larger than this is refused (the capsule format keeps manifests far smaller). */
export const MAX_MANIFEST_BYTES = 16 * 1024 * 1024;
const MANIFEST_NAME = "manifest.json";
const MAX_DEPTH = 512;

export type SignatureReason = "verified" | "unsigned" | "key_mismatch" | "bad_signature" | "hash_mismatch";

/** Outcome of `verifyCapsuleSignature`; `valid` is true only for `reason === "verified"`. */
export interface SignatureCheck {
  valid: boolean;
  reason: SignatureReason;
  /** The manifest carries a signature value. */
  signed: boolean;
  /** The recomputed `sha256:<hex>` manifest hash (what is signed). */
  manifestHash: string;
  /** The `key_id` the manifest names (`null` when unsigned). */
  keyId: string | null;
  /** The `key_id` of the key checked against. */
  expectedKeyId: string;
  message: string;
}

/**
 * A manifest: JSON text (the manifest or a `{manifest_hash, manifest}` envelope), its UTF-8 bytes, a
 * parsed object or envelope, or (Node.js) a path to a `.bcz`, a capsule folder or a `manifest.json`.
 */
export type ManifestSource = string | Uint8Array | CapsuleManifestOut | Record<string, unknown>;
/** A signing key: the `SigningKeyOut` object, its JSON text, or a bare SPKI PEM public key. */
export type KeySource = SigningKeyOut | Record<string, unknown> | string | Uint8Array;

export interface VerifySignatureOptions {
  /** Must equal the recomputed hash (e.g. `CapsuleOut.manifest_hash`), else the result is `hash_mismatch`. */
  expectedManifestHash?: string | null | undefined;
}

/** Ed25519 verification is not possible in this runtime (no WebCrypto Ed25519). */
export class SignatureVerificationUnavailableError extends BugCloneError {
  static override readonly defaultCode: ErrorCode = "BACKEND_UNAVAILABLE";
  static readonly remediation = "run on Node.js 22 or newer (or a browser with WebCrypto Ed25519 support)";
}

// ------------------------------------------------------------------------------------------- canonical JSON
/** A JSON number exactly as written (Python keeps `int` and `float` apart; `JSON.parse` does not). */
class JsonNumber {
  constructor(readonly literal: string) {}
}
type JsonTree = null | boolean | string | JsonNumber | JsonTree[] | Map<string, JsonTree>;

const NUMBER = /-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][-+]?\d+)?/y;
const ESCAPES: Record<string, string> = { '"': '"', "\\": "\\", "/": "/", b: "\b", f: "\f", n: "\n", r: "\r", t: "\t" };

/** Parse JSON keeping number literals (duplicate keys: the last one wins, as in Python's `json`). */
function parseTree(text: string): JsonTree {
  let at = 0;
  const fail = (what: string): never => {
    throw new ValidationFailedError(`manifest is not valid JSON (${what} at offset ${at})`);
  };
  const space = (): void => {
    while (at < text.length && " \t\n\r".includes(text[at]!)) at += 1;
  };
  const string = (): string => {
    at += 1;
    let out = "";
    for (;;) {
      const start = at;
      while (at < text.length && text[at] !== '"' && text[at] !== "\\" && text[at]! >= " ") at += 1;
      out += text.slice(start, at);
      if (at >= text.length) fail("unterminated string");
      const char = text[at]!;
      if (char === '"') {
        at += 1;
        return out;
      }
      if (char < " ") fail("control character in string");
      const escape = text[at + 1];
      if (escape === "u") {
        const hex = text.slice(at + 2, at + 6);
        if (!/^[0-9a-fA-F]{4}$/u.test(hex)) fail("bad \\u escape");
        out += String.fromCharCode(Number.parseInt(hex, 16));
        at += 6;
      } else if (escape !== undefined && escape in ESCAPES) {
        out += ESCAPES[escape];
        at += 2;
      } else fail("bad escape");
    }
  };
  const value = (depth: number): JsonTree => {
    if (depth > MAX_DEPTH) fail("nesting too deep");
    space();
    const char = text[at];
    if (char === "{") {
      at += 1;
      const object = new Map<string, JsonTree>();
      space();
      if (text[at] === "}") {
        at += 1;
        return object;
      }
      for (;;) {
        space();
        if (text[at] !== '"') fail("expected a key");
        const key = string();
        space();
        if (text[at] !== ":") fail("expected ':'");
        at += 1;
        object.delete(key);
        object.set(key, value(depth + 1));
        space();
        if (text[at] === ",") at += 1;
        else if (text[at] === "}") {
          at += 1;
          return object;
        } else fail("expected ',' or '}'");
      }
    }
    if (char === "[") {
      at += 1;
      const array: JsonTree[] = [];
      space();
      if (text[at] === "]") {
        at += 1;
        return array;
      }
      for (;;) {
        array.push(value(depth + 1));
        space();
        if (text[at] === ",") at += 1;
        else if (text[at] === "]") {
          at += 1;
          return array;
        } else fail("expected ',' or ']'");
      }
    }
    if (char === '"') return string();
    for (const [word, result] of [
      ["true", true],
      ["false", false],
      ["null", null],
    ] as const) {
      if (text.startsWith(word, at)) {
        at += word.length;
        return result;
      }
    }
    NUMBER.lastIndex = at;
    const match = NUMBER.exec(text);
    if (!match) return fail("unexpected token");
    at += match[0].length;
    return new JsonNumber(match[0]);
  };
  const tree = value(0);
  space();
  if (at !== text.length) fail("trailing data");
  return tree;
}

/** A JavaScript value as a tree (integral numbers become integers, as `JSON.parse` already decided). */
function toTree(value: unknown, depth = 0): JsonTree {
  if (depth > MAX_DEPTH) throw new ValidationFailedError("manifest nesting too deep");
  if (value === null || typeof value === "boolean" || typeof value === "string") return value;
  if (typeof value === "bigint") return new JsonNumber(value.toString());
  if (typeof value === "number") {
    if (!Number.isFinite(value)) throw new ValidationFailedError("manifest contains a non-finite number");
    return new JsonNumber(Number.isInteger(value) && !Object.is(value, -0) ? BigInt(value).toString() : String(value));
  }
  if (Array.isArray(value)) return value.map((item) => toTree(item, depth + 1));
  if (value instanceof JsonNumber) return value;
  if (isRecord(value)) {
    const object = new Map<string, JsonTree>();
    for (const [key, item] of Object.entries(value)) if (item !== undefined) object.set(key, toTree(item, depth + 1));
    return object;
  }
  throw new ValidationFailedError(`manifest contains a value JSON cannot represent (${typeof value})`);
}

/** Python's `repr(float)`: shortest round-trip digits, fixed notation for exponents -4..15, else `1e+16`. */
export function pythonFloatRepr(value: number): string {
  if (!Number.isFinite(value)) throw new ValidationFailedError("manifest contains a non-finite number");
  if (value === 0) return Object.is(value, -0) ? "-0.0" : "0.0";
  const sign = value < 0 ? "-" : "";
  const [mantissa, exponent] = Math.abs(value).toExponential().split("e") as [string, string];
  const digits = mantissa.replace(".", "");
  const point = Number(exponent) + 1;
  if (point > -4 && point <= 16) {
    if (point <= 0) return `${sign}0.${"0".repeat(-point)}${digits}`;
    if (point >= digits.length) return `${sign}${digits}${"0".repeat(point - digits.length)}.0`;
    return `${sign}${digits.slice(0, point)}.${digits.slice(point)}`;
  }
  const exp = point - 1;
  const head = digits.length > 1 ? `${digits[0]}.${digits.slice(1)}` : digits;
  return `${sign}${head}e${exp < 0 ? "-" : "+"}${String(Math.abs(exp)).padStart(2, "0")}`;
}

function canonicalNumber(literal: string): string {
  if (/^-?\d+$/u.test(literal)) return BigInt(literal).toString();
  return pythonFloatRepr(Number(literal));
}

const LONE_SURROGATE = /\p{Cs}/u;

function canonicalString(value: string): string {
  if (LONE_SURROGATE.test(value)) throw new ValidationFailedError("manifest contains a lone UTF-16 surrogate");
  // JSON.stringify escapes exactly what Python's json.dumps(ensure_ascii=False) escapes once lone
  // surrogates are excluded: '"', '\\', \b \f \n \r \t and other C0 controls as lower-case \u00XX.
  return JSON.stringify(value);
}

function compareCodePoints(left: string, right: string): number {
  const a = Array.from(left);
  const b = Array.from(right);
  for (let index = 0; index < Math.min(a.length, b.length); index++) {
    const diff = a[index]!.codePointAt(0)! - b[index]!.codePointAt(0)!;
    if (diff !== 0) return diff;
  }
  return a.length - b.length;
}

function canonical(tree: JsonTree): string {
  if (tree === null) return "null";
  if (typeof tree === "boolean") return tree ? "true" : "false";
  if (typeof tree === "string") return canonicalString(tree);
  if (tree instanceof JsonNumber) return canonicalNumber(tree.literal);
  if (Array.isArray(tree)) return `[${tree.map(canonical).join(",")}]`;
  const keys = [...tree.keys()].sort(compareCodePoints);
  return `{${keys.map((key) => `${canonicalString(key)}:${canonical(tree.get(key)!)}`).join(",")}}`;
}

/**
 * The canonical JSON of `value` exactly as `bugclone_domain.canonical.canonical_json` writes it. A string
 * is parsed as JSON text first (number literals preserved); other values are taken as parsed JSON.
 */
export function canonicalJson(value: unknown): string {
  return canonical(typeof value === "string" ? parseTree(value) : toTree(value));
}

// ------------------------------------------------------------------------------------------- crypto
function subtle(): SubtleCrypto {
  const api = globalThis.crypto?.subtle;
  if (!api) {
    throw new SignatureVerificationUnavailableError("WebCrypto is not available in this runtime", {
      details: { remediation: SignatureVerificationUnavailableError.remediation },
    });
  }
  return api;
}

const encoder = new TextEncoder();

function hex(bytes: ArrayBuffer): string {
  return Array.from(new Uint8Array(bytes), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

async function sha256Hex(data: Uint8Array): Promise<string> {
  return hex(await subtle().digest("SHA-256", data as Uint8Array<ArrayBuffer>));
}

const PEM_BEGIN = "-----BEGIN PUBLIC KEY-----";
const PEM_END = "-----END PUBLIC KEY-----";

function pemBody(pem: string): Uint8Array {
  // indexOf, not a lazy regex: linear even on input made of repeated BEGIN markers.
  const start = pem.indexOf(PEM_BEGIN);
  const end = start < 0 ? -1 : pem.indexOf(PEM_END, start + PEM_BEGIN.length);
  if (end < 0) throw new ValidationFailedError("signing key is not a PEM public key");
  const base64 = pem.slice(start + PEM_BEGIN.length, end).replace(/\s+/gu, "");
  if (!/^[A-Za-z0-9+/]+={0,2}$/u.test(base64)) throw new ValidationFailedError("signing key is not a PEM public key");
  return Uint8Array.from(atob(base64), (char) => char.charCodeAt(0));
}

async function importEd25519(pem: string): Promise<CryptoKey> {
  const der = pemBody(pem);
  try {
    return await subtle().importKey("spki", der as Uint8Array<ArrayBuffer>, { name: "Ed25519" }, true, ["verify"]);
  } catch (error) {
    if (error instanceof Error && error.name === "NotSupportedError") {
      throw new SignatureVerificationUnavailableError("this runtime's WebCrypto has no Ed25519", {
        details: { remediation: SignatureVerificationUnavailableError.remediation },
        cause: error,
      });
    }
    throw new ValidationFailedError("capsule signing key must be an Ed25519 SPKI public key", { cause: error });
  }
}

/** Lower-case hex sha256 of the raw 32-byte Ed25519 key (`SigningKeyOut.fingerprint_sha256`). */
export async function publicKeyFingerprint(publicKeyPem: string): Promise<string> {
  const key = await importEd25519(publicKeyPem);
  return sha256Hex(new Uint8Array(await subtle().exportKey("raw", key)));
}

function decodeText(data: Uint8Array, what: string): string {
  try {
    return new TextDecoder("utf-8", { fatal: true }).decode(data);
  } catch {
    throw new ValidationFailedError(`${what} is not valid UTF-8`);
  }
}

/**
 * A checked `SigningKeyOut` from the API object, its JSON text, or a bare SPKI PEM. `fingerprint_sha256`
 * must be the sha256 of the PEM's raw key and `key_id` must be `"sha256:" + fingerprint_sha256`; a
 * tampered or mismatched key throws `ValidationFailedError`.
 */
export async function loadSigningKey(source: KeySource): Promise<SigningKeyOut> {
  let value: unknown = source;
  if (source instanceof Uint8Array) value = decodeText(source, "signing key");
  if (typeof value === "string") {
    const text = value.trim();
    if (text.startsWith("{")) {
      try {
        value = JSON.parse(text);
      } catch {
        throw new ValidationFailedError("signing key JSON is not valid");
      }
    } else {
      const fingerprint = await publicKeyFingerprint(text);
      return {
        key_id: `sha256:${fingerprint}`,
        algorithm: "ed25519",
        public_key_pem: `${text}\n`,
        fingerprint_sha256: fingerprint,
      };
    }
  }
  if (!isRecord(value)) throw new ValidationFailedError("signing key must be a SigningKeyOut object");
  const { key_id: keyId, public_key_pem: pem, fingerprint_sha256: fingerprint, algorithm } = value;
  if (typeof keyId !== "string" || typeof pem !== "string" || typeof fingerprint !== "string") {
    throw new ValidationFailedError("signing key needs key_id, public_key_pem and fingerprint_sha256");
  }
  if (algorithm !== undefined && algorithm !== "ed25519") {
    throw new ValidationFailedError("capsule signing key must be Ed25519");
  }
  if (!/^[0-9a-f]{64}$/u.test(fingerprint) || keyId !== `sha256:${fingerprint}`) {
    throw new ValidationFailedError('signing key key_id must be "sha256:" + fingerprint_sha256');
  }
  if ((await publicKeyFingerprint(pem)) !== fingerprint) {
    throw new ValidationFailedError("signing key fingerprint does not match its public key");
  }
  return { key_id: keyId, algorithm: "ed25519", public_key_pem: pem, fingerprint_sha256: fingerprint };
}

// ------------------------------------------------------------------------------------------- manifests
interface RawManifest {
  manifest: Map<string, JsonTree>;
  /** The `manifest_hash` of a `{manifest_hash, manifest}` envelope. */
  envelopeHash: string | null;
}

function unwrap(tree: JsonTree): RawManifest {
  if (!(tree instanceof Map)) throw new ValidationFailedError("manifest must be a JSON object");
  const inner = tree.get("manifest");
  if (inner instanceof Map) {
    const hash = tree.get("manifest_hash");
    return { manifest: inner, envelopeHash: typeof hash === "string" && hash ? hash : null };
  }
  return { manifest: tree, envelopeHash: null };
}

function parseManifestText(text: string): RawManifest {
  if (text.length > MAX_MANIFEST_BYTES)
    throw new ValidationFailedError(`${MANIFEST_NAME} exceeds ${MAX_MANIFEST_BYTES} bytes`);
  return unwrap(parseTree(text));
}

async function rawManifest(source: ManifestSource): Promise<RawManifest> {
  if (source instanceof Uint8Array) return parseManifestText(decodeText(source, MANIFEST_NAME));
  if (typeof source === "string") {
    if (source.trimStart().startsWith("{")) return parseManifestText(source);
    return parseManifestText(decodeText(await readManifestFile(source), MANIFEST_NAME));
  }
  return unwrap(toTree(source));
}

/** `sha256:<hex>` over the canonical JSON of the manifest without `signature` (the signed message). */
export async function manifestHash(source: ManifestSource): Promise<string> {
  return hashOf((await rawManifest(source)).manifest);
}

async function hashOf(manifest: Map<string, JsonTree>): Promise<string> {
  const unsigned = new Map(manifest);
  unsigned.delete("signature");
  return `sha256:${await sha256Hex(encoder.encode(canonical(unsigned)))}`;
}

function base64Bytes(value: string): Uint8Array | undefined {
  if (!/^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/u.test(value)) return undefined;
  return Uint8Array.from(atob(value), (char) => char.charCodeAt(0));
}

/**
 * Verify a capsule manifest's Ed25519 signature against the deployment's published key, offline.
 *
 * `options.expectedManifestHash` (e.g. `CapsuleOut.manifest_hash`) and the hash an API envelope carries
 * must equal the recomputed hash, else the result is `hash_mismatch`. Throws `ValidationFailedError` for
 * an unusable key or manifest and `SignatureVerificationUnavailableError` without WebCrypto Ed25519.
 */
export async function verifyCapsuleSignature(
  manifest: ManifestSource,
  key: KeySource,
  options: VerifySignatureOptions = {},
): Promise<SignatureCheck> {
  const signingKey = await loadSigningKey(key);
  const raw = await rawManifest(manifest);
  const computed = await hashOf(raw.manifest);
  const claimed = [options.expectedManifestHash, raw.envelopeHash].filter((hash): hash is string => Boolean(hash));
  const result = (reason: SignatureReason, message: string, keyId: string | null, signed: boolean): SignatureCheck => ({
    valid: reason === "verified",
    reason,
    signed,
    manifestHash: computed,
    keyId,
    expectedKeyId: signingKey.key_id,
    message,
  });

  const signature = raw.manifest.get("signature");
  const value = signature instanceof Map ? signature.get("value") : undefined;
  const named = signature instanceof Map ? signature.get("key_id") : undefined;
  const keyId = signature instanceof Map ? (typeof named === "string" ? named : "") : null;
  const signed = typeof value === "string" && value !== "";
  if (claimed.some((hash) => hash !== computed)) {
    return result("hash_mismatch", "the manifest does not hash to the expected manifest hash", keyId, signed);
  }
  if (!signed) return result("unsigned", "the manifest carries no signature", null, false);
  if (keyId !== signingKey.key_id) {
    return result(
      "key_mismatch",
      `signed with ${keyId || "an unnamed key"}, not with ${signingKey.key_id}`,
      keyId,
      true,
    );
  }
  const rawSignature = base64Bytes(value);
  if (!rawSignature) return result("bad_signature", "the signature is not valid base64", keyId, true);
  const publicKey = await importEd25519(signingKey.public_key_pem);
  const ok = await subtle().verify(
    { name: "Ed25519" },
    publicKey,
    rawSignature as Uint8Array<ArrayBuffer>,
    encoder.encode(computed),
  );
  if (!ok) return result("bad_signature", "the signature does not verify under the signing key", keyId, true);
  return result("verified", `signature by ${keyId} verified`, keyId, true);
}

// ------------------------------------------------------------------------------------------- files (Node.js)
/**
 * (Node.js) The bytes of `manifest.json` from a `.bcz` archive, a capsule folder or a manifest file. The
 * archive is read through its central directory (stored or deflated entries, ZIP64 included); only the
 * manifest entry is read and its CRC-32 is checked.
 */
export async function readManifestFile(path: string): Promise<Uint8Array> {
  const fs = await import("node:fs/promises");
  const nodePath = await import("node:path");
  const handle = await openManifestSource(fs, nodePath, path);
  try {
    const size = (await handle.stat()).size;
    const zipped = await readZipEntry(handle, size, MANIFEST_NAME);
    if (zipped !== null) return zipped;
    if (size > MAX_MANIFEST_BYTES)
      throw new ValidationFailedError(`${MANIFEST_NAME} exceeds ${MAX_MANIFEST_BYTES} bytes`);
    return await readAt(handle, 0, size);
  } finally {
    await handle.close();
  }
}

type FsPromises = typeof import("node:fs/promises");
type FileHandle = Awaited<ReturnType<FsPromises["open"]>>;

/** Open `path` (or `path/manifest.json` for a folder) and check the type on the open handle, not the path. */
async function openManifestSource(
  fs: FsPromises,
  nodePath: typeof import("node:path"),
  path: string,
): Promise<FileHandle> {
  let handle: FileHandle | null = null;
  try {
    handle = await fs.open(path, "r");
  } catch (error) {
    if ((error as { code?: unknown }).code !== "EISDIR") throw error;
  }
  if (handle !== null) {
    const info = await handle.stat();
    if (info.isFile()) return handle;
    await handle.close();
    if (!info.isDirectory()) throw new ValidationFailedError(`${path} is not a file or a capsule folder`);
  }
  const inner = await fs.open(nodePath.join(path, MANIFEST_NAME), "r");
  if (!(await inner.stat()).isFile()) {
    await inner.close();
    throw new ValidationFailedError(`${MANIFEST_NAME} in ${path} is not a regular file`);
  }
  return inner;
}

interface FileReader {
  read(buffer: Uint8Array, offset: number, length: number, position: number): Promise<{ bytesRead: number }>;
}

async function readAt(handle: FileReader, position: number, length: number): Promise<Uint8Array> {
  const buffer = new Uint8Array(length);
  let done = 0;
  while (done < length) {
    const { bytesRead } = await handle.read(buffer, done, length - done, position + done);
    if (bytesRead === 0) throw new ValidationFailedError("capsule archive is truncated");
    done += bytesRead;
  }
  return buffer;
}

const EOCD = 0x06054b50;
const ZIP64_LOCATOR = 0x07064b50;
const ZIP64_EOCD = 0x06064b50;
const CENTRAL = 0x02014b50;
const LOCAL = 0x04034b50;
const MAX_CENTRAL_DIRECTORY = 64 * 1024 * 1024;

function u64(view: DataView, offset: number): number {
  const value = view.getBigUint64(offset, true);
  if (value > BigInt(Number.MAX_SAFE_INTEGER)) throw new ValidationFailedError("capsule archive offset is too large");
  return Number(value);
}

/** The entry `name` of a ZIP file, `null` when the file is not a ZIP archive. */
async function readZipEntry(handle: FileReader, size: number, name: string): Promise<Uint8Array | null> {
  if (size < 22) return null;
  const tailLength = Math.min(size, 22 + 0xffff);
  const tail = await readAt(handle, size - tailLength, tailLength);
  const tailView = new DataView(tail.buffer, tail.byteOffset, tail.byteLength);
  let eocd = -1;
  for (let index = tailLength - 22; index >= 0; index--) {
    if (tailView.getUint32(index, true) === EOCD && index + 22 + tailView.getUint16(index + 20, true) <= tailLength) {
      eocd = index;
      break;
    }
  }
  if (eocd < 0) return null;
  let entries = tailView.getUint16(eocd + 10, true);
  let cdSize = tailView.getUint32(eocd + 12, true);
  let cdOffset = tailView.getUint32(eocd + 16, true);
  if (entries === 0xffff || cdSize === 0xffffffff || cdOffset === 0xffffffff) {
    const locatorAt = size - tailLength + eocd - 20;
    if (locatorAt < 0) throw new ValidationFailedError("capsule archive has a broken ZIP64 directory");
    const locator = new DataView((await readAt(handle, locatorAt, 20)).buffer);
    if (locator.getUint32(0, true) !== ZIP64_LOCATOR)
      throw new ValidationFailedError("capsule archive has a broken ZIP64 directory");
    const record = new DataView((await readAt(handle, u64(locator, 8), 56)).buffer);
    if (record.getUint32(0, true) !== ZIP64_EOCD)
      throw new ValidationFailedError("capsule archive has a broken ZIP64 directory");
    entries = u64(record, 32);
    cdSize = u64(record, 40);
    cdOffset = u64(record, 48);
  }
  if (cdSize > MAX_CENTRAL_DIRECTORY || cdOffset + cdSize > size) {
    throw new ValidationFailedError("capsule archive central directory is invalid");
  }
  const directory = await readAt(handle, cdOffset, cdSize);
  const view = new DataView(directory.buffer, directory.byteOffset, directory.byteLength);
  const decoder = new TextDecoder("utf-8");
  let at = 0;
  for (let index = 0; index < entries; index++) {
    if (at + 46 > cdSize || view.getUint32(at, true) !== CENTRAL) {
      throw new ValidationFailedError("capsule archive central directory is invalid");
    }
    const flags = view.getUint16(at + 8, true);
    const method = view.getUint16(at + 10, true);
    const crc = view.getUint32(at + 16, true);
    let compressed = view.getUint32(at + 20, true);
    let uncompressed = view.getUint32(at + 24, true);
    const nameLength = view.getUint16(at + 28, true);
    const extraLength = view.getUint16(at + 30, true);
    const commentLength = view.getUint16(at + 32, true);
    let local = view.getUint32(at + 42, true);
    const entryName = decoder.decode(directory.subarray(at + 46, at + 46 + nameLength));
    if (entryName === name) {
      let extra = at + 46 + nameLength;
      const extraEnd = extra + extraLength;
      while (extra + 4 <= extraEnd) {
        const id = view.getUint16(extra, true);
        const length = view.getUint16(extra + 2, true);
        if (id === 0x0001) {
          let field = extra + 4;
          if (uncompressed === 0xffffffff) [uncompressed, field] = [u64(view, field), field + 8];
          if (compressed === 0xffffffff) [compressed, field] = [u64(view, field), field + 8];
          if (local === 0xffffffff) local = u64(view, field);
        }
        extra += 4 + length;
      }
      if (flags & 0x1) throw new ValidationFailedError(`${name} in the capsule archive is encrypted`);
      if (uncompressed > MAX_MANIFEST_BYTES)
        throw new ValidationFailedError(`${name} exceeds ${MAX_MANIFEST_BYTES} bytes`);
      const header = new DataView((await readAt(handle, local, 30)).buffer);
      if (header.getUint32(0, true) !== LOCAL)
        throw new ValidationFailedError("capsule archive entry header is invalid");
      const start = local + 30 + header.getUint16(26, true) + header.getUint16(28, true);
      if (start + compressed > size) throw new ValidationFailedError("capsule archive is truncated");
      const data = await readAt(handle, start, compressed);
      const zlib = await import("node:zlib");
      let content: Uint8Array;
      if (method === 0) content = data;
      else if (method === 8) {
        try {
          content = zlib.inflateRawSync(data, { maxOutputLength: MAX_MANIFEST_BYTES + 1 });
        } catch (error) {
          throw new ValidationFailedError(`${name} in the capsule archive cannot be inflated`, { cause: error });
        }
      } else throw new ValidationFailedError(`${name} uses an unsupported compression method (${method})`);
      if (content.byteLength !== uncompressed || zlib.crc32(content) >>> 0 !== crc) {
        throw new ValidationFailedError(`${name} in the capsule archive is corrupt (size or CRC-32 mismatch)`);
      }
      return content;
    }
    at += 46 + nameLength + extraLength + commentLength;
  }
  throw new ValidationFailedError(`the capsule archive has no ${name}`);
}
