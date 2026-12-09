import { createServer } from "node:http";
import type { Socket } from "node:net";
import { requestPinned } from "./transport.ts";

export class BrowserPolicyError extends Error {
  readonly code: string;
  constructor(code: string, message: string) {
    super(message);
    this.code = code;
  }
}

function withAbort<T>(promise: Promise<T>, signal: AbortSignal): Promise<T> {
  if (signal.aborted) return Promise.reject(signal.reason);
  return new Promise<T>((resolve, reject) => {
    const onAbort = () => reject(signal.reason);
    signal.addEventListener("abort", onAbort, { once: true });
    promise
      .then(resolve, reject)
      .finally(() => signal.removeEventListener("abort", onAbort));
  });
}

/** Reject Chromium's native network path. Only CDP-fulfilled GETs reach a remote host. */
export async function createBrowserNetworkBarrier(
  onBlocked: () => void,
): Promise<{
  proxyUrl: string;
  close: () => Promise<void>;
}> {
  const sockets = new Set<Socket>();
  const server = createServer((_request, response) => {
    onBlocked();
    response.writeHead(403, { Connection: "close" });
    response.end();
  });
  server.maxConnections = 32;
  server.headersTimeout = 1000;
  server.requestTimeout = 1000;
  server.keepAliveTimeout = 1;
  server.on("connection", (socket) => {
    sockets.add(socket);
    socket.setTimeout(1000, () => socket.destroy());
    socket.once("close", () => sockets.delete(socket));
  });
  server.on("connect", (_request, socket) => {
    onBlocked();
    socket.end(
      "HTTP/1.1 403 Forbidden\r\nConnection: close\r\nContent-Length: 0\r\n\r\n",
    );
  });
  server.on("upgrade", (_request, socket) => {
    onBlocked();
    socket.destroy();
  });
  await new Promise<void>((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => {
      server.off("error", reject);
      resolve();
    });
  });
  const address = server.address();
  if (!address || typeof address === "string") {
    server.close();
    throw new Error("Could not create the browser network barrier.");
  }
  return {
    proxyUrl: `http://127.0.0.1:${address.port}`,
    close: async () => {
      for (const socket of sockets) socket.destroy();
      await new Promise<void>((resolve) => server.close(() => resolve()));
    },
  };
}

export function browserRequestHeaders(
  initialUrl: string,
  requestUrl: string,
  browserHeaders: Record<string, string>,
  extraHeaders: Record<string, string>,
): Record<string, string> {
  const sameOrigin = new URL(initialUrl).origin === new URL(requestUrl).origin;
  const headers: Record<string, string> = {};
  const ordinaryHeaders = new Set([
    "accept",
    "accept-language",
    "user-agent",
    "range",
    "origin",
    "referer",
    "cookie",
    "authorization",
    "cache-control",
    "pragma",
    "if-none-match",
    "if-modified-since",
    "sec-fetch-dest",
    "sec-fetch-mode",
    "sec-fetch-site",
    "sec-fetch-user",
  ]);
  for (const [name, value] of Object.entries(browserHeaders)) {
    const lower = name.toLowerCase();
    if (!ordinaryHeaders.has(lower)) continue;
    if (!sameOrigin && ["authorization", "cookie", "referer"].includes(lower))
      continue;
    headers[name] = value;
  }
  if (sameOrigin) {
    for (const [name, value] of Object.entries(extraHeaders)) {
      for (const existing of Object.keys(headers))
        if (existing.toLowerCase() === name.toLowerCase())
          delete headers[existing];
      headers[name] = value;
    }
  }
  return headers;
}

export function createBrowserRequestPolicy(options: {
  initialUrl: string;
  headers: Record<string, string>;
  allowPrivateIp: boolean;
  maxBytes: number;
  timeoutMs: number;
  signal: AbortSignal;
  send: (method: string, params: Record<string, unknown>) => Promise<unknown>;
  request?: typeof requestPinned;
  maxConcurrentRequests?: number;
  maxQueuedRequests?: number;
  maxBufferedBytes?: number;
  onDocument?: (document: {
    url: string;
    bytes: Buffer;
    contentType: string | null;
    contentDisposition: string | null;
    status: number;
    frameId: string;
  }) => Promise<boolean>;
}): {
  handle: (params: Record<string, unknown>) => Promise<void>;
  throwIfFailed: () => void;
  abort: () => void;
} {
  let failure: Error | null = null;
  const controllers = new Set<AbortController>();
  let bufferedBytes = 0;
  let activeRequests = 0;
  const queue: Array<{ resolve: () => void; reject: (error: Error) => void }> =
    [];
  const maxConcurrent = options.maxConcurrentRequests ?? 8;
  const maxQueued = options.maxQueuedRequests ?? 64;
  const maxBuffered =
    options.maxBufferedBytes ?? Math.min(options.maxBytes, 256 * 1024 * 1024);
  const fail = (error: unknown) => {
    failure ??=
      error instanceof Error
        ? error
        : new Error("Browser request policy failed.");
    for (const controller of controllers) controller.abort(failure);
    for (const pending of queue.splice(0)) pending.reject(failure);
  };
  const onAbort = () => fail(options.signal.reason);
  if (options.signal.aborted) onAbort();
  else options.signal.addEventListener("abort", onAbort, { once: true });
  const acquireSlot = async () => {
    if (failure) throw failure;
    if (activeRequests < maxConcurrent) {
      activeRequests += 1;
      return;
    }
    if (queue.length >= maxQueued)
      throw new BrowserPolicyError(
        "BROWSER_QUEUE_LIMIT",
        "The controlled browser reached its queued GET limit. Use manual headed handoff.",
      );
    await new Promise<void>((resolve, reject) =>
      queue.push({ resolve, reject }),
    );
  };
  const releaseSlot = () => {
    activeRequests -= 1;
    if (!failure && queue.length > 0) {
      activeRequests += 1;
      queue.shift()!.resolve();
    }
  };
  return {
    throwIfFailed: () => {
      if (failure) throw failure;
    },
    abort: () => {
      options.signal.removeEventListener("abort", onAbort);
      fail(
        new BrowserPolicyError(
          "BROWSER_REQUEST_ABORTED",
          "Browser requests were stopped.",
        ),
      );
    },
    handle: async (params) => {
      const requestId = String(params.requestId ?? "");
      const request = params.request as
        | { url?: string; method?: string; headers?: Record<string, string> }
        | undefined;
      const controller = new AbortController();
      let admitted = false;
      let heldBytes = 0;
      let stallTimer: ReturnType<typeof setTimeout> | undefined;
      const resetTimer = () => {
        if (stallTimer) clearTimeout(stallTimer);
        stallTimer = setTimeout(
          () =>
            controller.abort(
              new BrowserPolicyError(
                "BROWSER_RESPONSE_STALLED",
                "The controlled browser response stalled. Use manual headed handoff or adjust the stall timeout.",
              ),
            ),
          options.timeoutMs,
        );
      };
      try {
        await acquireSlot();
        admitted = true;
        controllers.add(controller);
        if (failure) throw failure;
        if (!request?.url || request.method !== "GET") {
          throw new BrowserPolicyError(
            "BROWSER_GET_REQUIRED",
            "The isolated browser supports controlled GET requests. Use manual headed handoff for this interaction.",
          );
        }
        const url = new URL(request.url);
        if (!/^https?:$/.test(url.protocol) || url.username || url.password) {
          throw new BrowserPolicyError(
            "BROWSER_URL_POLICY_BLOCKED",
            "The isolated browser requires HTTP(S) URLs without embedded credentials.",
          );
        }
        resetTimer();
        const signal = AbortSignal.any([options.signal, controller.signal]);
        const response = await withAbort(
          (options.request ?? requestPinned)(
            url.href,
            browserRequestHeaders(
              options.initialUrl,
              url.href,
              request.headers ?? {},
              options.headers,
            ),
            signal,
            options.allowPrivateIp,
          ),
          signal,
        );
        resetTimer();
        const chunks: Uint8Array[] = [];
        let total = 0;
        const reader = response.body?.getReader();
        if (reader) {
          try {
            while (true) {
              const { done, value } = await withAbort(reader.read(), signal);
              if (done) break;
              total += value.byteLength;
              if (total > options.maxBytes)
                throw new BrowserPolicyError(
                  "BROWSER_RESPONSE_TOO_LARGE",
                  "Browser GET response exceeded the byte limit.",
                );
              if (bufferedBytes + value.byteLength > maxBuffered)
                throw new BrowserPolicyError(
                  "BROWSER_MEMORY_LIMIT",
                  "The controlled browser reached its buffered response byte limit. Use manual headed handoff.",
                );
              bufferedBytes += value.byteLength;
              heldBytes += value.byteLength;
              chunks.push(value);
              resetTimer();
            }
          } catch (error) {
            await reader.cancel().catch(() => undefined);
            throw error;
          }
        }
        const bytes = Buffer.concat(chunks);
        if (
          params.resourceType === "Document" &&
          options.onDocument &&
          (await options.onDocument({
            url: url.href,
            bytes,
            contentType: response.headers.get("content-type"),
            contentDisposition: response.headers.get("content-disposition"),
            status: response.status,
            frameId: String(params.frameId ?? ""),
          }))
        ) {
          await options.send("Fetch.failRequest", {
            requestId,
            errorReason: "Aborted",
          });
          return;
        }
        const responseHeaders = [...response.headers.entries()]
          .filter(
            ([name]) =>
              !/^(content-length|content-encoding|connection|transfer-encoding)$/i.test(
                name,
              ),
          )
          .map(([name, value]) => ({ name, value }));
        await options.send("Fetch.fulfillRequest", {
          requestId,
          responseCode: response.status,
          responseHeaders,
          body: bytes.toString("base64"),
        });
      } catch (error) {
        fail(error);
        await options
          .send("Fetch.failRequest", {
            requestId,
            errorReason: "BlockedByClient",
          })
          .catch(() => undefined);
      } finally {
        if (stallTimer) clearTimeout(stallTimer);
        bufferedBytes -= heldBytes;
        controllers.delete(controller);
        if (admitted) releaseSlot();
      }
    },
  };
}
