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
      ["192.88.99.0", 24],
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
    // Only ordinary global unicast addresses are eligible. Exclude transition,
    // special-purpose and documentation prefixes inside that range.
    const words = ip.split(":");
    const first = Number.parseInt(words[0] || "0", 16);
    const second = Number.parseInt(words[1] || "0", 16);
    return !(first >= 0x2000 && first < 0x4000) ||
      (first === 0x2001 && (second < 0x200 || second === 0xdb8)) ||
      first === 0x2002 || (first === 0x3fff && second < 0x1000);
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
export function checkedUrl(urlStr: string, allowPrivateIp: boolean): URL {
  const parsed = new URL(urlStr);
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new SsrfBlockedError("Only HTTP and HTTPS destinations are supported.");
  }
  if (parsed.username || parsed.password) {
    throw new SsrfBlockedError("Credentials embedded in URLs are not accepted.");
  }
  if (!allowPrivateIp && isPrivateHostname(parsed.hostname)) {
    throw new SsrfBlockedError("Blocked private/loopback/reserved destination.");
  }
  return parsed;
}

export async function resolveAllowedAddresses(
  urlStr: string, options: { allowPrivateIp: boolean },
): Promise<Array<{ address: string; family: 4 | 6 }>> {
  const target = checkedUrl(urlStr, options.allowPrivateIp);
  const host = target.hostname.replace(/^\[|\]$/g, "");
  const family = net.isIP(host);
  const records = family ? [{ address: host, family }] : await lookup(host, { all: true });
  if (!records.length || records.some(r => !net.isIP(r.address) ||
    (!options.allowPrivateIp && isPrivateOrReservedIp(r.address)))) {
    throw new SsrfBlockedError("Destination did not resolve exclusively to permitted addresses.");
  }
  return records.map(({ address, family }) => ({ address, family: family as 4 | 6 }));
}

export async function assertPublicUrl(
  urlStr: string, options: { allowPrivateIp: boolean; resolveDns?: boolean },
): Promise<void> {
  if (options.resolveDns === false) checkedUrl(urlStr, options.allowPrivateIp);
  else await resolveAllowedAddresses(urlStr, options);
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
