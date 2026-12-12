/**
 * Minimal, extensible Solana wallet provider adapter for signature-only authentication.
 *
 * Supports Phantom (`window.phantom.solana` / `window.solana`) initially while keeping
 * a clean `SolanaWalletProvider` interface so additional Solana wallets (Solflare,
 * Backpack, Wallet Standard) can be registered without rewriting authentication flows.
 *
 * Security invariants:
 * - Signature-only (`signMessage`); never sends transactions or requests private keys.
 * - Wallet connection alone NEVER grants access; backend signature verification and
 *   HttpOnly session cookies are authoritative.
 */

export interface SolanaPublicKeyLike {
  toBase58(): string;
}

export interface SolanaWalletProvider {
  readonly name: string;
  readonly isPhantom?: boolean;
  publicKey?: SolanaPublicKeyLike | null;
  connect(): Promise<{ publicKey: SolanaPublicKeyLike }>;
  disconnect(): Promise<void>;
  signMessage(
    message: Uint8Array,
    display?: "utf8" | "hex"
  ): Promise<{ signature: Uint8Array; publicKey?: SolanaPublicKeyLike } | Uint8Array>;
}

declare global {
  interface Window {
    phantom?: {
      solana?: SolanaWalletProvider;
    };
    solana?: SolanaWalletProvider;
  }
}

export type WalletErrorCode =
  | "wallet_unavailable"
  | "user_rejected"
  | "sign_failed";

export class WalletAdapterError extends Error {
  readonly code: WalletErrorCode;

  constructor(code: WalletErrorCode, message: string) {
    super(message);
    this.name = "WalletAdapterError";
    this.code = code;
  }
}

const B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz";

/** Encode raw bytes (e.g. 64-byte Ed25519 signature) into canonical Base58. */
export function encodeBase58(bytes: Uint8Array): string {
  if (bytes.length === 0) return "";
  let leadingZeros = 0;
  while (leadingZeros < bytes.length && bytes[leadingZeros] === 0) {
    leadingZeros += 1;
  }

  const digits: number[] = [0];
  for (let i = leadingZeros; i < bytes.length; i += 1) {
    let carry = bytes[i];
    for (let j = 0; j < digits.length; j += 1) {
      const value = digits[j] * 256 + carry;
      digits[j] = value % 58;
      carry = Math.floor(value / 58);
    }
    while (carry > 0) {
      digits.push(carry % 58);
      carry = Math.floor(carry / 58);
    }
  }

  let out = "1".repeat(leadingZeros);
  for (let i = digits.length - 1; i >= 0; i -= 1) {
    out += B58_ALPHABET[digits[i]];
  }
  return out;
}

/** Detect an injected Phantom Solana wallet provider in the browser. */
export function detectPhantomProvider(): SolanaWalletProvider | null {
  if (typeof window === "undefined") return null;
  const phantom = window.phantom?.solana;
  if (phantom?.isPhantom) return phantom;
  const legacy = window.solana;
  if (legacy?.isPhantom) return legacy;
  return null;
}

function isUserRejection(err: unknown): boolean {
  if (!err || typeof err !== "object") return false;
  const record = err as { code?: unknown; message?: unknown };
  if (record.code === 4001) return true;
  if (typeof record.message === "string") {
    const msg = record.message.toLowerCase();
    return msg.includes("reject") || msg.includes("cancel") || msg.includes("declined");
  }
  return false;
}

export async function connectSolanaWallet(
  provider: SolanaWalletProvider
): Promise<string> {
  try {
    const resp = await provider.connect();
    const address = resp.publicKey?.toBase58?.();
    if (!address) {
      throw new WalletAdapterError("sign_failed", "Wallet did not return a public key.");
    }
    return address;
  } catch (err) {
    if (err instanceof WalletAdapterError) throw err;
    if (isUserRejection(err)) {
      throw new WalletAdapterError("user_rejected", "Wallet connection request was rejected.");
    }
    throw new WalletAdapterError("sign_failed", "Unable to connect to the Solana wallet.");
  }
}

export async function signChallengeWithWallet(
  provider: SolanaWalletProvider,
  message: string
): Promise<string> {
  const encoded = new TextEncoder().encode(message);
  try {
    const signed = await provider.signMessage(encoded, "utf8");
    const sigBytes = signed instanceof Uint8Array ? signed : signed.signature;
    if (!(sigBytes instanceof Uint8Array) || sigBytes.length !== 64) {
      throw new WalletAdapterError(
        "sign_failed",
        "Wallet returned an unexpected signature format."
      );
    }
    return encodeBase58(sigBytes);
  } catch (err) {
    if (err instanceof WalletAdapterError) throw err;
    if (isUserRejection(err)) {
      throw new WalletAdapterError("user_rejected", "Signature request was rejected in wallet.");
    }
    throw new WalletAdapterError("sign_failed", "Failed to sign authentication challenge.");
  }
}
