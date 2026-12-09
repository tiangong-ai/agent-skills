import http from "node:http";
import https from "node:https";
import { Readable } from "node:stream";
import { pipeline } from "node:stream/promises";
import { createBrotliDecompress, createGunzip, createInflate } from "node:zlib";
import { checkedUrl, resolveAllowedAddresses } from "./ssrf.ts";

/** Persist only the resource path. Query strings may carry short-lived access grants. */
export function evidenceUrl(raw: string): string {
  try {
    const url = new URL(raw);
    if (url.protocol !== "https:" && url.protocol !== "http:") return "";
    return url.origin + url.pathname;
  } catch {
    return "";
  }
}

/** One GET to a vetted address. Keep the original hostname for Host, SNI and TLS verification. */
export async function requestPinned(
  raw: string,
  headers: Record<string, string>,
  signal: AbortSignal,
  allowPrivateIp: boolean,
): Promise<Response> {
  const url = checkedUrl(raw, allowPrivateIp);
  signal.throwIfAborted();
  const client = url.protocol === "https:" ? https : http;
  const wireHeaders = new Headers(headers);
  for (const name of [
    "host",
    "connection",
    "proxy-authorization",
    "proxy-connection",
    "content-length",
    "transfer-encoding",
    "upgrade",
    "expect",
  ]) {
    wireHeaders.delete(name);
  }
  wireHeaders.set("accept-encoding", "gzip, deflate, br");
  return new Promise((resolve, reject) => {
    const request = client.get(
      url,
      {
        headers: Object.fromEntries(wireHeaders),
        agent: false,
        signal,
        lookup(_hostname, opts, callback) {
          resolveAllowedAddresses(raw, { allowPrivateIp }).then((records) => {
            if (opts.all) callback(null, records);
            else callback(null, records[0]!.address, records[0]!.family);
          }, (error: NodeJS.ErrnoException) => callback(error, []));
        },
      },
      (incoming) => {
        try {
          const status = incoming.statusCode!;
          const responseHeaders = new Headers();
          for (let i = 0; i < incoming.rawHeaders.length; i += 2) {
            responseHeaders.append(
              incoming.rawHeaders[i]!,
              incoming.rawHeaders[i + 1]!,
            );
          }
          if ([204, 205, 304].includes(status)) {
            incoming.resume();
            resolve(new Response(null, { status, headers: responseHeaders }));
            return;
          }
          let body: Readable = incoming;
          const encoding = responseHeaders
            .get("content-encoding")
            ?.trim()
            .toLowerCase();
          if (encoding && encoding !== "identity") {
            const decoder =
              encoding === "gzip"
                ? createGunzip()
                : encoding === "br"
                  ? createBrotliDecompress()
                  : encoding === "deflate"
                    ? createInflate()
                    : undefined;
            if (!decoder) throw new Error("Unsupported HTTP content encoding.");
            void pipeline(incoming, decoder).catch(() => {
              /* propagated by the response stream */
            });
            body = decoder;
            responseHeaders.delete("content-encoding");
            responseHeaders.delete("content-length");
          }
          resolve(
            new Response(Readable.toWeb(body) as ReadableStream<Uint8Array>, {
              status,
              headers: responseHeaders,
            }),
          );
        } catch (err) {
          incoming.destroy();
          reject(err);
        }
      },
    );
    request.once("error", reject);
  });
}
