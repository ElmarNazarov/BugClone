// SPDX-License-Identifier: Apache-2.0
/**
 * Offline capsule signature verification against a capsule signed by the real Python signer
 * (tests/fixtures/signed-capsule.json, made by tests/fixtures/make_signed_capsule.py) and canonical JSON
 * vectors produced by `bugclone_domain.canonical.canonical_json`. Synthetic data only.
 */
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { crc32 } from "node:zlib";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import {
  ValidationFailedError,
  canonicalJson,
  loadSigningKey,
  manifestHash,
  publicKeyFingerprint,
  pythonFloatRepr,
  readManifestFile,
  verifyCapsuleSignature,
  type SigningKeyOut,
} from "../src/index.js";

interface Fixture {
  key: SigningKeyOut;
  manifest_hash: string;
  manifest_json: string;
  bcz_base64: string;
}

const HERE = dirname(fileURLToPath(import.meta.url));
const fixture = JSON.parse(await readFile(join(HERE, "fixtures", "signed-capsule.json"), "utf8")) as Fixture;

/** Produced by `bugclone_domain.canonical.canonical_json` / `content_hash` (Python) for the same JSON text. */
const PYTHON_VECTORS: Array<{ text: string; canonical: string; hash: string }> = [
  {
    text: '{"b": 1.0, "a": [0.5, 1e16, 1e-5, 0.0001, -0.0, 100.0, 1E5, 0.1, 5e-324, 1.7976931348623157e308]}',
    canonical: '{"a":[0.5,1e+16,1e-05,0.0001,-0.0,100.0,100000.0,0.1,5e-324,1.7976931348623157e+308],"b":1.0}',
    hash: "sha256:2c52b4e772170ff5c74989a3231f4ecb32285bf765fbd035a6e7dd1fd277964e",
  },
  {
    text: '{"n": [123456789012345678901234567890, -0, 0, -17, 12345678901234567.0, 1e15, 1e22, 2.5e-7, 123.456]}',
    canonical:
      '{"n":[123456789012345678901234567890,0,0,-17,1.2345678901234568e+16,1000000000000000.0,1e+22,2.5e-07,123.456]}',
    hash: "sha256:e2d8b8bb2b9257765be45f16091627c96fc7f08a0c6189324482d96f396a2831",
  },
  {
    text: '{"\\ud83d\\ude00": 1, "\\uffff": 2, "z": 3, "\\u00e9": 4, "A": 5, "": 6}',
    canonical: '{"":6,"A":5,"z":3,"é":4,"￿":2,"😀":1}',
    hash: "sha256:5977ccd37ffd2127989b577eea4828bfce2bdebdc2c79027a5a2929f8d18c5c3",
  },
  {
    text: '{"s": "quote\\" back\\\\ nl\\n tab\\t cr\\r bs\\b ff\\f ctl\\u0001 del\\u007f ls\\u2028 slash\\/ uni\\u00e9"}',
    canonical: '{"s":"quote\\" back\\\\ nl\\n tab\\t cr\\r bs\\b ff\\f ctl\\u0001 del\u007f ls  slash/ unié"}',
    hash: "sha256:2636aac9ab993346794eecbd249780491e4e1c1c9584933229427bed57bc7ad6",
  },
  {
    text: '{"dup": 1, "dup": 2, "nested": {"y": [true, false, null, {}, []], "x": "v"}}',
    canonical: '{"dup":2,"nested":{"x":"v","y":[true,false,null,{},[]]}}',
    hash: "sha256:9283a49b33c64232ac5cbd99d5a51d6faccfe5b0d52762c1e4ceba5d93227da0",
  },
];

async function sha256(text: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return `sha256:${Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("")}`;
}

/** A minimal stored (uncompressed) ZIP writer for archive edge cases. */
function storedZip(entries: Array<{ name: string; data: Uint8Array; crc?: number }>): Uint8Array {
  const locals: Uint8Array[] = [];
  const centrals: Uint8Array[] = [];
  let offset = 0;
  for (const entry of entries) {
    const name = new TextEncoder().encode(entry.name);
    const crc = entry.crc ?? crc32(entry.data);
    const local = new DataView(new ArrayBuffer(30));
    local.setUint32(0, 0x04034b50, true);
    local.setUint16(4, 20, true);
    local.setUint32(14, crc, true);
    local.setUint32(18, entry.data.length, true);
    local.setUint32(22, entry.data.length, true);
    local.setUint16(26, name.length, true);
    const central = new DataView(new ArrayBuffer(46));
    central.setUint32(0, 0x02014b50, true);
    central.setUint16(4, 20, true);
    central.setUint16(6, 20, true);
    central.setUint32(16, crc, true);
    central.setUint32(20, entry.data.length, true);
    central.setUint32(24, entry.data.length, true);
    central.setUint16(28, name.length, true);
    central.setUint32(42, offset, true);
    locals.push(new Uint8Array(local.buffer), name, entry.data);
    centrals.push(new Uint8Array(central.buffer), name);
    offset += 30 + name.length + entry.data.length;
  }
  const directorySize = centrals.reduce((total, part) => total + part.length, 0);
  const end = new DataView(new ArrayBuffer(22));
  end.setUint32(0, 0x06054b50, true);
  end.setUint16(8, entries.length, true);
  end.setUint16(10, entries.length, true);
  end.setUint32(12, directorySize, true);
  end.setUint32(16, offset, true);
  return Buffer.concat([...locals, ...centrals, new Uint8Array(end.buffer)]);
}

async function otherKeyPem(algorithm: "Ed25519" | "ECDSA" = "Ed25519"): Promise<string> {
  const pair =
    algorithm === "Ed25519"
      ? ((await crypto.subtle.generateKey({ name: "Ed25519" }, true, ["sign", "verify"])) as CryptoKeyPair)
      : await crypto.subtle.generateKey({ name: "ECDSA", namedCurve: "P-256" }, true, ["sign", "verify"]);
  const der = Buffer.from(await crypto.subtle.exportKey("spki", pair.publicKey)).toString("base64");
  return `-----BEGIN PUBLIC KEY-----\n${der.match(/.{1,64}/gu)!.join("\n")}\n-----END PUBLIC KEY-----\n`;
}

let dir: string;
beforeEach(async () => {
  dir = await mkdtemp(join(tmpdir(), "bctest-sdk-signing-"));
});
afterEach(async () => {
  await rm(dir, { recursive: true, force: true });
});

describe("canonical JSON (bugclone_domain.canonical)", () => {
  it.each(PYTHON_VECTORS)("[TH-12] [FR-36] matches Python for $text", async ({ text, canonical, hash }) => {
    expect(canonicalJson(text)).toBe(canonical);
    expect(await sha256(canonicalJson(text))).toBe(hash);
  });

  it("[TH-12] formats floats like Python's repr", () => {
    const cases: Array<[number, string]> = [
      [1, "1.0"],
      [-0, "-0.0"],
      [0.1, "0.1"],
      [1e-4, "0.0001"],
      [1e-5, "1e-05"],
      [1e15, "1000000000000000.0"],
      [1e16, "1e+16"],
      [-2.5e-7, "-2.5e-07"],
      [123456.789, "123456.789"],
      [1.5e300, "1.5e+300"],
    ];
    for (const [value, repr] of cases) expect(pythonFloatRepr(value), String(value)).toBe(repr);
    expect(() => pythonFloatRepr(Number.NaN)).toThrow(ValidationFailedError);
  });

  it("[TH-12] refuses what Python's canonical_json refuses", () => {
    for (const bad of ['{"a": NaN}', '{"a": 1e400}', '{"a": "\\ud800"}', '{"a": 1} x', '{"a": "\u0001"}', "{'a': 1}"]) {
      expect(() => canonicalJson(bad), bad).toThrow(ValidationFailedError);
    }
    expect(canonicalJson({ b: [1, 0.5, null], a: { c: true }, skip: undefined })).toBe(
      '{"a":{"c":true},"b":[1,0.5,null]}',
    );
  });
});

describe("signing keys", () => {
  it("[TH-12] loads the published key, a bare PEM and its JSON, and checks the fingerprint", async () => {
    expect(await publicKeyFingerprint(fixture.key.public_key_pem)).toBe(fixture.key.fingerprint_sha256);
    expect(await loadSigningKey(fixture.key)).toEqual(fixture.key);
    expect((await loadSigningKey(JSON.stringify(fixture.key))).key_id).toBe(fixture.key.key_id);
    const bare = await loadSigningKey(new TextEncoder().encode(fixture.key.public_key_pem));
    expect([bare.key_id, bare.fingerprint_sha256]).toEqual([fixture.key.key_id, fixture.key.fingerprint_sha256]);
  });

  it("[TH-12] refuses tampered, mismatched and non-Ed25519 keys", async () => {
    const zero = "0".repeat(64);
    await expect(
      loadSigningKey({ ...fixture.key, fingerprint_sha256: zero, key_id: `sha256:${zero}` }),
    ).rejects.toThrow(/does not match/u);
    await expect(loadSigningKey({ ...fixture.key, key_id: `sha256:${zero}` })).rejects.toThrow(/key_id/u);
    await expect(loadSigningKey({ ...fixture.key, algorithm: "rsa" })).rejects.toThrow(/Ed25519/u);
    await expect(loadSigningKey(await otherKeyPem("ECDSA"))).rejects.toBeInstanceOf(ValidationFailedError);
    await expect(loadSigningKey("not a key")).rejects.toThrow(/PEM/u);
    await expect(loadSigningKey({ key_id: "x" })).rejects.toBeInstanceOf(ValidationFailedError);
  });

  it("[TH-09] [TH-12] rejects a PEM of repeated BEGIN markers in linear time", async () => {
    const started = performance.now();
    await expect(loadSigningKey("-----BEGIN PUBLIC KEY-----".repeat(20_000))).rejects.toThrow(/PEM/u);
    const blank = "-----BEGIN PUBLIC KEY-----\n\n-----END PUBLIC KEY-----";
    await expect(loadSigningKey(blank)).rejects.toThrow(/PEM/u);
    expect(performance.now() - started).toBeLessThan(1000);
  });
});

describe("capsule signatures", () => {
  it("[TH-12] [FR-36] verifies the Python-signed manifest text and keeps its float literals", async () => {
    const check = await verifyCapsuleSignature(fixture.manifest_json, fixture.key, {
      expectedManifestHash: fixture.manifest_hash,
    });
    expect(check).toEqual({
      valid: true,
      reason: "verified",
      signed: true,
      manifestHash: fixture.manifest_hash,
      keyId: fixture.key.key_id,
      expectedKeyId: fixture.key.key_id,
      message: `signature by ${fixture.key.key_id} verified`,
    });
    expect(fixture.manifest_json).toContain("1.0");
    expect(await manifestHash(fixture.manifest_json)).toBe(fixture.manifest_hash);
    // JSON.parse turns 1.0 into 1: a parsed object no longer hashes like the signed text.
    expect(await manifestHash(JSON.parse(fixture.manifest_json) as Record<string, unknown>)).not.toBe(
      fixture.manifest_hash,
    );
    const envelope = `{"manifest_hash": "${fixture.manifest_hash}", "manifest": ${fixture.manifest_json}}`;
    expect((await verifyCapsuleSignature(envelope, fixture.key)).reason).toBe("verified");
  });

  it("[TH-12] [FR-36] reads the manifest from a .bcz, a capsule folder and a manifest file", async () => {
    const bcz = join(dir, "signed.bcz");
    await writeFile(bcz, Buffer.from(fixture.bcz_base64, "base64"));
    expect(new TextDecoder().decode(await readManifestFile(bcz))).toBe(fixture.manifest_json);
    expect((await verifyCapsuleSignature(bcz, fixture.key)).reason).toBe("verified");
    const folder = join(dir, "capsule");
    await mkdir(folder);
    await writeFile(join(folder, "manifest.json"), fixture.manifest_json);
    expect((await verifyCapsuleSignature(folder, fixture.key)).valid).toBe(true);
    expect((await verifyCapsuleSignature(join(folder, "manifest.json"), fixture.key)).valid).toBe(true);
    const stored = join(dir, "stored.bcz");
    await writeFile(
      stored,
      storedZip([{ name: "manifest.json", data: new TextEncoder().encode(fixture.manifest_json) }]),
    );
    expect((await verifyCapsuleSignature(stored, fixture.key)).valid).toBe(true);
  });

  it("[TH-12] refuses archives without a manifest or with a corrupt one", async () => {
    const data = new TextEncoder().encode(fixture.manifest_json);
    const missing = join(dir, "missing.bcz");
    await writeFile(missing, storedZip([{ name: "README.md", data: new TextEncoder().encode("synthetic\n") }]));
    await expect(verifyCapsuleSignature(missing, fixture.key)).rejects.toThrow(/no manifest.json/u);
    const corrupt = join(dir, "corrupt.bcz");
    await writeFile(corrupt, storedZip([{ name: "manifest.json", data, crc: (crc32(data) + 1) >>> 0 }]));
    await expect(verifyCapsuleSignature(corrupt, fixture.key)).rejects.toThrow(/CRC-32/u);
    await expect(verifyCapsuleSignature(join(dir, "absent.bcz"), fixture.key)).rejects.toThrow();
  });

  it("[TH-12] reports tampering, unsigned manifests, other keys and broken signatures", async () => {
    const tampered = fixture.manifest_json.replace("VERIFIED_REPRODUCTION", "NO_REPRODUCTION");
    expect(tampered).not.toBe(fixture.manifest_json);
    const bad = await verifyCapsuleSignature(tampered, fixture.key);
    expect([bad.valid, bad.reason, bad.signed]).toEqual([false, "bad_signature", true]);
    const pinned = await verifyCapsuleSignature(tampered, fixture.key, { expectedManifestHash: fixture.manifest_hash });
    expect(pinned.reason).toBe("hash_mismatch");
    const envelope = `{"manifest_hash": "sha256:${"0".repeat(64)}", "manifest": ${fixture.manifest_json}}`;
    expect((await verifyCapsuleSignature(envelope, fixture.key)).reason).toBe("hash_mismatch");

    const manifest = JSON.parse(fixture.manifest_json) as Record<string, unknown>;
    const signature = manifest["signature"] as { key_id: string; value: string };
    const unsigned = fixture.manifest_json.replace(/"signature": \{[^}]*\}/u, '"signature": null');
    const none = await verifyCapsuleSignature(unsigned, fixture.key);
    expect([none.valid, none.reason, none.signed, none.keyId]).toEqual([false, "unsigned", false, null]);
    expect(none.manifestHash).toBe(fixture.manifest_hash);

    const other = await verifyCapsuleSignature(fixture.manifest_json, await otherKeyPem());
    expect([other.reason, other.keyId]).toEqual(["key_mismatch", signature.key_id]);
    expect(other.message).toContain(`signed with ${signature.key_id}`);

    const garbled = fixture.manifest_json.replace(signature.value, "not base64!");
    expect((await verifyCapsuleSignature(garbled, fixture.key)).reason).toBe("bad_signature");
    const flipped = signature.value.startsWith("A") ? `B${signature.value.slice(1)}` : `A${signature.value.slice(1)}`;
    const forged = await verifyCapsuleSignature(fixture.manifest_json.replace(signature.value, flipped), fixture.key);
    expect([forged.reason, forged.message]).toEqual([
      "bad_signature",
      "the signature does not verify under the signing key",
    ]);
  });
});
