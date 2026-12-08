import { lookup } from "node:dns/promises";
import net from "node:net";

export class SsrfBlockedError extends Error {
  readonly code = "PRIVATE_IP_BLOCKED";

  constructor(message: string) {
    super(message);
    this.name = "SsrfBlockedError";
  }
}

function parseIpv4(ip: string): number | null {
  const parts = ip.split(".");
  if (parts.length !== 4) return null;
  let value = 0;
  for (const part of parts) {
    if (!/^\d+$/.test(part)) return null;
    const octet = Number(part);
    if (octet < 0 || octet > 255) return null;
    value = ((value << 8) | octet) >>> 0;
  }
  return value;
}

function ipv4InCidr(val: number, base: number, prefix: number): boolean {
  const mask = prefix === 0 ? 0 : (0xffffffff << (32 - prefix)) >>> 0;
  return (val & mask) === (base & mask);
}

/**
 * Return true when an IPv4 or IPv6 literal falls in loopback, private, link-local,
 * carrier-grade NAT, unspecified, multicast, or reserved address space.
 */
export function isPrivateOrReservedIp(rawIp: string): boolean {
  const ip = rawIp.replace(/^\[|\]$/g, "").split("%")[0]!.toLowerCase();
  const ver = net.isIP(ip);
  if (ver === 4) {
    const val = parseIpv4(ip);
    if (val === null) return true;
    const blockedRanges: Array<[string, number]> = [
      ["0.0.0.0", 8],
      ["10.0.0.0", 8],
      ["100.64.0.0", 10],
      ["127.0.0.0", 8],
      ["169.254.0.0", 16],
      ["172.16.0.0", 12],
      ["192.0.0.0", 24],
      ["192.0.2.0", 24],
      ["192.168.0.0", 16],
      ["198.18.0.0", 15],
      ["198.51.100.0", 24],
      ["203.0.113.0", 24],
      ["224.0.0.0", 4],
      ["240.0.0.0", 4],
    ];
    return blockedRanges.some(([base, prefix]) => {
      const baseVal = parseIpv4(base)!;
      return ipv4InCidr(val, baseVal, prefix);
    });
  }

  if (ver === 6) {
    if (ip === "::" || ip === "::1") return true;
    if (ip.startsWith("::ffff:")) {
      const mapped = ip.slice("::ffff:".length);
      if (net.isIP(mapped) === 4) {
        return isPrivateOrReservedIp(mapped);
      }
      const hexParts = mapped.split(":");
      if (hexParts.length === 2) {
        const hi = parseInt(hexParts[0]!, 16);
        const lo = parseInt(hexParts[1]!, 16);
        if (!Number.isNaN(hi) && !Number.isNaN(lo)) {
          const ipv4 = `${(hi >> 8) & 0xff}.${hi & 0xff}.${(lo >> 8) & 0xff}.${lo & 0xff}`;
          return isPrivateOrReservedIp(ipv4);
        }
      }
    }
    // Unique local (fc00::/7 => fc.. / fd..), link-local (fe80::/10 => fe80..febf), multicast (ff00::/8)
    const firstWordHex = ip.split(":")[0] || "0";
    const firstWord = parseInt(firstWordHex, 16);
    if (!Number.isNaN(firstWord)) {
      if ((firstWord & 0xfe00) === 0xfc00) return true;
      if ((firstWord & 0xffc0) === 0xfe80) return true;
      if ((firstWord & 0xff00) === 0xff00) return true;
    }
    return false;
  }

  return false;
}

/**
 * Return true for obvious private/local hostnames or literal private IPs.
 */
export function isPrivateHostname(rawHostname: string): boolean {
  const hostname = rawHostname.replace(/^\[|\]$/g, "").trim().toLowerCase().replace(/\.+$/, "");
  if (!hostname) return true;
  if (
    hostname === "localhost" ||
    hostname.endsWith(".localhost") ||
    hostname.endsWith(".local") ||
    hostname.endsWith(".internal") ||
    hostname === "metadata.google.internal" ||
    hostname === "metadata"
  ) {
    return true;
  }
  if (net.isIP(hostname) !== 0) {
    return isPrivateOrReservedIp(hostname);
  }
  return false;
}

/**
 * Enforce SSRF protections on external URLs unless allowPrivateIp is explicitly enabled.
 */
export async function assertPublicUrl(
  urlStr: string,
  options: { allowPrivateIp: boolean; resolveDns?: boolean },
): Promise<void> {
  const parsed = new URL(urlStr);
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new SsrfBlockedError(`Refused non-HTTP(S) protocol: ${parsed.protocol}`);
  }
  if (options.allowPrivateIp) {
    return;
  }

  const hostname = parsed.hostname;
  if (isPrivateHostname(hostname)) {
    throw new SsrfBlockedError(
      `Blocked private/loopback/reserved host '${hostname}' (pass --allow-private-ip only for explicit local fixtures).`,
    );
  }

  if (options.resolveDns !== false && net.isIP(hostname.replace(/^\[|\]$/g, "")) === 0) {
    try {
      const records = await lookup(hostname, { all: true });
      for (const rec of records) {
        if (isPrivateOrReservedIp(rec.address)) {
          throw new SsrfBlockedError(
            `Blocked host '${hostname}' resolving to private/reserved IP '${rec.address}'.`,
          );
        }
      }
    } catch (err) {
      if (err instanceof SsrfBlockedError) {
        throw err;
      }
      // Allow NXDOMAIN / offline DNS errors to proceed so normal transport handling reports HTTP_TRANSPORT_ERROR cleanly.
    }
  }
}

/**
 * Validate an explicit CDP endpoint URL; only loopback ws(s)/http(s) endpoints are permitted.
 */
export function validateLoopbackCdpUrl(rawUrl: string): string {
  let parsed: URL;
  try {
    parsed = new URL(rawUrl);
  } catch {
    throw new Error(`Invalid --cdp-url: ${rawUrl}`);
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "ws:") {
    throw new Error(
      `--cdp-url must use http:// or ws:// protocol targeting loopback (got: ${parsed.protocol})`,
    );
  }
  const host = parsed.hostname.replace(/^\[|\]$/g, "").toLowerCase();
  if (host !== "127.0.0.1" && host !== "localhost" && host !== "::1") {
    throw new Error(
      `--cdp-url must target loopback only (127.0.0.1, localhost, or [::1]); refused host '${parsed.hostname}'.`,
    );
  }
  return parsed.toString();
}
