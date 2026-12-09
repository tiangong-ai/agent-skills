import assert from "node:assert/strict";
import type { PathLike } from "node:fs";
import fsPromises, {
  mkdtemp,
  mkdir,
  readFile,
  rm,
  writeFile,
} from "node:fs/promises";
import { syncBuiltinESMExports } from "node:module";
import { createServer } from "node:http";
import os from "node:os";
import path from "node:path";
import { randomUUID } from "node:crypto";
import test from "node:test";
import { htmlToCleanMarkdown } from "../lib/markdown.ts";
import { runHttpAcquire } from "../lib/http.ts";
import {
  commitFileWithManifest,
  inspectFileBytes,
  sha256OfFile,
  writeAtomicallyInDir,
} from "../lib/validate.ts";
import * as validation from "../lib/validate.ts";
import {
  createOleFixture,
  createXlsxFixture,
  createZipFixture,
} from "./support/file-fixtures.ts";

test("ZIP contents determine Office formats and must match the expected extension", () => {
  const archive = createZipFixture({
    "README.txt": "Supplementary report attachments.",
  });
  assert.equal(inspectFileBytes(archive, ".zip").ok, true);
  assert.equal(inspectFileBytes(archive, ".pdf").ok, false);
  assert.equal(inspectFileBytes(archive, ".xlsx").ok, false);
  for (const deflate of [false, true]) {
    const workbook = createXlsxFixture(deflate);
    assert.equal(inspectFileBytes(workbook, ".xlsx").ok, true);
    assert.equal(inspectFileBytes(workbook).detectedFormat, "xlsx");
    assert.equal(inspectFileBytes(workbook, ".docx").ok, false);
  }
  assert.equal(
    inspectFileBytes(archive.subarray(0, archive.length - 10), ".zip").ok,
    false,
  );
  const corrupted = Buffer.from(createXlsxFixture());
  corrupted[corrupted.indexOf("Sheet1") + 5] = "2".charCodeAt(0);
  assert.equal(inspectFileBytes(corrupted, ".xlsx").ok, false);
});

test("Office recognition checks the package relationships and main XML part", () => {
  const incomplete = createZipFixture({
    "[Content_Types].xml":
      '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>',
    "xl/workbook.xml": "This download did not contain a workbook XML document.",
  });
  assert.equal(inspectFileBytes(incomplete, ".xlsx").ok, false);
  const invalidMainPart = createZipFixture({
    "[Content_Types].xml":
      '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/></Types>',
    "_rels/.rels":
      '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>',
    "xl/workbook.xml": "The response does not contain an XML workbook.",
  });
  assert.equal(inspectFileBytes(invalidMainPart, ".xlsx").ok, false);
  for (const [format, mainPart, root, namespace, contentType] of [
    [
      "docx",
      "word/document.xml",
      "document",
      "wordprocessingml",
      "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
    ],
    [
      "pptx",
      "ppt/presentation.xml",
      "presentation",
      "presentationml",
      "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
    ],
  ] as const) {
    const file = createZipFixture(
      {
        "[Content_Types].xml": `<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Override PartName="/${mainPart}" ContentType="${contentType}"/></Types>`,
        "_rels/.rels": `<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="${mainPart}"/></Relationships>`,
        [mainPart]: `<${root} xmlns="http://schemas.openxmlformats.org/${namespace}/2006/main"/>`,
      },
      true,
    );
    assert.equal(inspectFileBytes(file, `.${format}`).ok, true);
    assert.equal(inspectFileBytes(file).detectedFormat, format);
    assert.equal(inspectFileBytes(file, ".xlsx").ok, false);
  }
  for (const [format, mime] of [
    ["ods", "spreadsheet"],
    ["odt", "text"],
  ]) {
    const file = createZipFixture({
      mimetype: `application/vnd.oasis.opendocument.${mime}`,
      "content.xml":
        '<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"/>',
      "META-INF/manifest.xml":
        '<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0"/>',
    });
    assert.equal(inspectFileBytes(file, `.${format}`).ok, true);
  }
});

test("OLE Office streams and image signatures must match the expected extension", () => {
  for (const [stream, extension] of [
    ["Workbook", ".xls"],
    ["WordDocument", ".doc"],
    ["PowerPoint Document", ".ppt"],
  ]) {
    const file = createOleFixture(stream!);
    assert.equal(inspectFileBytes(file, extension).ok, true);
    assert.equal(inspectFileBytes(file, ".pdf").ok, false);
    assert.equal(
      inspectFileBytes(file, extension === ".doc" ? ".xls" : ".doc").ok,
      false,
    );
  }
  const png = Buffer.from(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jfN0AAAAASUVORK5CYII=",
    "base64",
  );
  assert.equal(inspectFileBytes(png, ".png").ok, true);
  assert.equal(inspectFileBytes(png, ".pdf").ok, false);
  assert.equal(inspectFileBytes(png, ".jpeg").ok, false);
});

test("AI cleanup preserves visible aria-hidden=false content", () => {
  const paragraph =
    "The expanded product panel reports 3150 MJ of thermal energy per tonne and 108 kWh of electricity per tonne.";
  const visible = htmlToCleanMarkdown(
    `<article aria-hidden="false"><p>${paragraph}</p></article>`,
    "https://fixture.example/report",
    { aiTargeted: true },
  );
  assert.equal(visible.text, paragraph);
  const hidden = htmlToCleanMarkdown(
    `<article aria-hidden="true"><p>${paragraph}</p></article>`,
    "https://fixture.example/report",
    { aiTargeted: true },
  );
  assert.equal(hidden.text, "");
});

test("Markdown evidence links use resource paths while preserving their visible labels", () => {
  const result = htmlToCleanMarkdown(
    '<p><a href="/report.pdf?download=1#page=2">Report</a> <a href="mailto:contact@example.org">Contact</a></p>',
    "https://fixture.example/product",
    { aiTargeted: true },
  );
  assert.match(
    result.markdown,
    /\[Report\]\(https:\/\/fixture\.example\/report\.pdf\)/,
  );
  assert.doesNotMatch(result.markdown, /download=|#page=|mailto:/);
  assert.match(result.markdown, /Contact/);
});

function fileManifest(runId: string) {
  return {
    runId,
    requestedUrl: "https://fixture.example/report.txt",
    finalUrl: "https://fixture.example/report.txt",
    modeUsed: "http" as const,
    kind: "file" as const,
    contentType: "text/plain",
    detectedFormat: "txt",
    accessBasis: "public_http" as const,
    acquiredAt: new Date().toISOString(),
    timingsMs: { total: 0 },
  };
}

test("concurrent no-overwrite commits retain distinct files and matching manifests", async () => {
  const directory = await mkdtemp(path.join(os.tmpdir(), "acquire-publish-"));
  try {
    const contents = [
      "First independent report",
      "Second independent report",
      "Third independent report",
    ];
    const results = await Promise.all(
      contents.map(async (content) => {
        const runId = randomUUID();
        return commitFileWithManifest({
          outDir: directory,
          targetFilename: "report.txt",
          runId,
          overwrite: false,
          bytesData: Buffer.from(content),
          manifest: fileManifest(runId),
        });
      }),
    );
    assert.equal(
      new Set(results.map((result) => result.savedPath)).size,
      contents.length,
    );
    for (const [index, result] of results.entries()) {
      assert.equal(await readFile(result.savedPath, "utf8"), contents[index]);
      const manifest = JSON.parse(await readFile(result.manifestPath, "utf8"));
      assert.equal(manifest.savedPath, result.savedPath);
      assert.equal(manifest.sha256, await sha256OfFile(result.savedPath));
    }
    const companionPaths = await Promise.all(
      contents.map((content) =>
        writeAtomicallyInDir(
          directory,
          "report.md",
          content,
          randomUUID(),
          false,
        ),
      ),
    );
    assert.equal(new Set(companionPaths).size, contents.length);
    for (const [index, filename] of companionPaths.entries())
      assert.equal(await readFile(filename, "utf8"), contents[index]);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("an existing sidecar also reserves its filename when overwrite is disabled", async () => {
  const directory = await mkdtemp(path.join(os.tmpdir(), "acquire-sidecar-"));
  try {
    const existing = path.join(directory, "report.txt.acquire.json");
    await writeFile(existing, "Existing independent provenance");
    const runId = randomUUID();
    const result = await commitFileWithManifest({
      outDir: directory,
      targetFilename: "report.txt",
      runId,
      overwrite: false,
      bytesData: Buffer.from("New report"),
      manifest: fileManifest(runId),
    });
    assert.notEqual(result.manifestPath, existing);
    assert.equal(
      await readFile(existing, "utf8"),
      "Existing independent provenance",
    );
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("a failed overwrite preserves the previous file when the sidecar path is unavailable", async () => {
  const directory = await mkdtemp(path.join(os.tmpdir(), "acquire-rollback-"));
  try {
    const filename = path.join(directory, "report.txt");
    await writeFile(filename, "Previous report");
    await mkdir(filename + ".acquire.json");
    const runId = randomUUID();
    await assert.rejects(
      commitFileWithManifest({
        outDir: directory,
        targetFilename: "report.txt",
        runId,
        overwrite: true,
        bytesData: Buffer.from("Replacement report"),
        manifest: fileManifest(runId),
      }),
    );
    assert.equal(await readFile(filename, "utf8"), "Previous report");
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("concurrent page exports commit a single basename for every companion", async () => {
  const directory = await mkdtemp(
    path.join(os.tmpdir(), "acquire-page-group-"),
  );
  try {
    await writeFile(
      path.join(directory, "report.md"),
      "Existing independent notes",
    );
    const results = await Promise.all(
      ["first", "second"].map(async (value) => {
        const runId = randomUUID();
        const result = await validation.commitPageWithManifest({
          outDir: directory,
          targetFilename: "report.html",
          runId,
          overwrite: false,
          bytesData: Buffer.from(`<html><body>${value}</body></html>`),
          text: value,
          markdown: `# ${value}\n`,
          links: [],
          networkResources: [],
          manifest: {
            ...fileManifest(runId),
            kind: "page",
            contentType: "text/html",
            detectedFormat: "html",
          },
        });
        return { ...result, value, runId };
      }),
    );
    assert.equal(new Set(results.map((result) => result.savedPath)).size, 2);
    for (const result of results) {
      const stem = path.parse(result.savedPath).name;
      assert.notEqual(stem, "report");
      assert.equal(path.basename(result.textPath), `${stem}.txt`);
      assert.equal(path.basename(result.markdownPath!), `${stem}.md`);
      assert.equal(path.basename(result.linksPath), `${stem}.links.json`);
      assert.equal(
        path.basename(result.networkLinksPath!),
        `${stem}.network-links.json`,
      );
      assert.equal(
        await readFile(result.textPath, "utf8"),
        result.value + "\n",
      );
      assert.equal(
        JSON.parse(await readFile(result.manifestPath, "utf8")).runId,
        result.runId,
      );
    }
    assert.equal(
      await readFile(path.join(directory, "report.md"), "utf8"),
      "Existing independent notes",
    );
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("page overwrite validates all companion paths before changing any previous result", async () => {
  const directory = await mkdtemp(
    path.join(os.tmpdir(), "acquire-page-rollback-"),
  );
  try {
    const htmlPath = path.join(directory, "report.html");
    await writeFile(htmlPath, "Previous HTML");
    await writeFile(path.join(directory, "report.txt"), "Previous text");
    await writeFile(htmlPath + ".acquire.json", "Previous manifest");
    await mkdir(path.join(directory, "report.links.json"));
    const runId = randomUUID();
    await assert.rejects(
      validation.commitPageWithManifest({
        outDir: directory,
        targetFilename: "report.html",
        runId,
        overwrite: true,
        bytesData: Buffer.from("Replacement HTML"),
        text: "Replacement text",
        links: [],
        manifest: { ...fileManifest(runId), kind: "page" },
      }),
    );
    assert.equal(await readFile(htmlPath, "utf8"), "Previous HTML");
    assert.equal(
      await readFile(path.join(directory, "report.txt"), "utf8"),
      "Previous text",
    );
    assert.equal(
      await readFile(htmlPath + ".acquire.json", "utf8"),
      "Previous manifest",
    );
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("concurrent explicit page overwrites retain one complete result group", async () => {
  const directory = await mkdtemp(
    path.join(os.tmpdir(), "acquire-page-overwrite-"),
  );
  try {
    const results = await Promise.allSettled(
      ["first", "second", "third"].map(async (value) => {
        const runId = randomUUID();
        const result = await validation.commitPageWithManifest({
          outDir: directory,
          targetFilename: "report.html",
          runId,
          overwrite: true,
          bytesData: Buffer.from(value),
          text: value,
          markdown: value,
          links: [],
          manifest: { ...fileManifest(runId), kind: "page" },
        });
        return { ...result, value, runId };
      }),
    );
    const successful = results.filter(
      (result) => result.status === "fulfilled",
    );
    assert.ok(successful.length > 0);
    const manifest = JSON.parse(
      await readFile(path.join(directory, "report.html.acquire.json"), "utf8"),
    );
    const winner = successful.find(
      (result) => result.value.runId === manifest.runId,
    );
    assert.ok(winner);
    assert.equal(
      await readFile(path.join(directory, "report.html"), "utf8"),
      winner.value.value,
    );
    assert.equal(
      await readFile(path.join(directory, "report.txt"), "utf8"),
      winner.value.value + "\n",
    );
    assert.equal(
      await readFile(path.join(directory, "report.md"), "utf8"),
      winner.value.value,
    );
    assert.equal(
      manifest.sha256,
      await sha256OfFile(path.join(directory, "report.html")),
    );
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("a filesystem failure during page publication restores every previous companion", async (t) => {
  const directory = await mkdtemp(
    path.join(os.tmpdir(), "acquire-page-io-rollback-"),
  );
  const runId = randomUUID();
  const originalRename = fsPromises.rename;
  try {
    const previous = await validation.commitPageWithManifest({
      outDir: directory,
      targetFilename: "report.html",
      runId,
      overwrite: false,
      bytesData: Buffer.from("Previous HTML"),
      text: "Previous text",
      markdown: "Previous Markdown",
      links: [],
      manifest: { ...fileManifest(runId), kind: "page" },
    });
    let failed = false;
    const renameMock = t.mock.method(
      fsPromises,
      "rename",
      async (source: PathLike, target: PathLike) => {
        if (!failed && target === previous.linksPath) {
          failed = true;
          throw Object.assign(new Error("Fixture disk write failed"), {
            code: "EIO",
          });
        }
        return originalRename(source, target);
      },
    );
    syncBuiltinESMExports();
    try {
      const replacementId = randomUUID();
      await assert.rejects(
        validation.commitPageWithManifest({
          outDir: directory,
          targetFilename: "report.html",
          runId: replacementId,
          overwrite: true,
          bytesData: Buffer.from("Replacement HTML"),
          text: "Replacement text",
          links: [],
          manifest: { ...fileManifest(replacementId), kind: "page" },
        }),
        /Fixture disk write failed/,
      );
      assert.equal(failed, true);
    } finally {
      renameMock.mock.restore();
      syncBuiltinESMExports();
    }
    assert.equal(await readFile(previous.savedPath, "utf8"), "Previous HTML");
    assert.equal(await readFile(previous.textPath, "utf8"), "Previous text\n");
    assert.equal(
      await readFile(previous.markdownPath!, "utf8"),
      "Previous Markdown",
    );
    assert.equal(
      JSON.parse(await readFile(previous.manifestPath, "utf8")).runId,
      runId,
    );
    assert.equal(
      JSON.parse(await readFile(previous.manifestPath, "utf8")).sha256,
      await sha256OfFile(previous.savedPath),
    );
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("page overwrite preserves independently existing companions outside this request", async () => {
  const directory = await mkdtemp(
    path.join(os.tmpdir(), "acquire-page-independent-"),
  );
  try {
    await writeFile(
      path.join(directory, "report.md"),
      "Independent research notes",
    );
    await writeFile(
      path.join(directory, "report.network-links.json"),
      "Independent link collection",
    );
    const runId = randomUUID();
    const result = await validation.commitPageWithManifest({
      outDir: directory,
      targetFilename: "report.html",
      runId,
      overwrite: true,
      bytesData: Buffer.from("New HTML"),
      text: "New text",
      links: [],
      manifest: { ...fileManifest(runId), kind: "page" },
    });
    assert.equal(result.markdownPath, undefined);
    assert.equal(result.networkLinksPath, undefined);
    assert.equal(
      await readFile(path.join(directory, "report.md"), "utf8"),
      "Independent research notes",
    );
    assert.equal(
      await readFile(path.join(directory, "report.network-links.json"), "utf8"),
      "Independent link collection",
    );
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("case and Unicode filename aliases share the same page reservation", async (t) => {
  const directory = await mkdtemp(
    path.join(os.tmpdir(), "acquire-page-alias-"),
  );
  const originalRename = fsPromises.rename;
  try {
    for (const [firstName, alias] of [
      ["Report.html", "report.html"],
      ["résumé.html", "re\u0301sume\u0301.html"],
    ]) {
      let enter: () => void;
      const entered = new Promise<void>((resolve) => {
        enter = resolve;
      });
      let release: () => void;
      const gate = new Promise<void>((resolve) => {
        release = resolve;
      });
      const firstPath = path.join(directory, firstName!);
      const renameMock = t.mock.method(
        fsPromises,
        "rename",
        async (source: PathLike, target: PathLike) => {
          if (target === firstPath) {
            enter!();
            await gate;
          }
          return originalRename(source, target);
        },
      );
      syncBuiltinESMExports();
      const firstId = randomUUID();
      const first = validation.commitPageWithManifest({
        outDir: directory,
        targetFilename: firstName!,
        runId: firstId,
        overwrite: true,
        bytesData: Buffer.from("First HTML"),
        text: "First text",
        links: [],
        manifest: { ...fileManifest(firstId), kind: "page" },
      });
      try {
        await entered;
        const secondId = randomUUID();
        await assert.rejects(
          validation.commitPageWithManifest({
            outDir: directory,
            targetFilename: alias!,
            runId: secondId,
            overwrite: true,
            bytesData: Buffer.from("Second HTML"),
            text: "Second text",
            links: [],
            manifest: { ...fileManifest(secondId), kind: "page" },
          }),
          /busy/,
        );
      } finally {
        release!();
        await first;
        renameMock.mock.restore();
        syncBuiltinESMExports();
      }
      assert.equal(await readFile(firstPath, "utf8"), "First HTML");
    }
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("HTTP page export uses one committed group and no-save-page returns only in-memory results", async () => {
  const directory = await mkdtemp(
    path.join(os.tmpdir(), "acquire-http-page-group-"),
  );
  const html =
    "<!doctype html><html><title>Product inventory</title><body><article>This product inventory reports 3150 MJ of thermal energy per tonne and 108 kWh of electricity per tonne.</article></body></html>";
  const server = createServer((_request, response) => {
    response.writeHead(200, { "content-type": "text/html" });
    response.end(html);
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  try {
    const options = {
      url: `http://127.0.0.1:${(server.address() as { port: number }).port}/report`,
      outDir: directory,
      mode: "http" as const,
      kind: "page" as const,
      timeoutSec: 2,
      maxBytes: 65536,
      headers: {},
      allowPrivateIp: true,
      savePage: true,
      aiTargeted: true,
      overwrite: false,
    } as Parameters<typeof runHttpAcquire>[0];
    const memory = await runHttpAcquire(
      { ...options, savePage: false },
      randomUUID(),
      Date.now(),
    );
    assert.equal(memory.status, "ok");
    assert.equal(memory.page?.htmlPath, undefined);
    assert.equal(memory.manifestPath, undefined);
    const result = await runHttpAcquire(options, randomUUID(), Date.now());
    assert.equal(result.status, "ok");
    assert.equal(await readFile(result.page!.htmlPath!, "utf8"), html);
    assert.match(await readFile(result.page!.textPath!, "utf8"), /3150 MJ/);
    assert.match(await readFile(result.page!.markdownPath!, "utf8"), /108 kWh/);
    assert.deepEqual(
      JSON.parse(await readFile(result.page!.linksPath!, "utf8")),
      [],
    );
    const manifest = JSON.parse(await readFile(result.manifestPath!, "utf8"));
    assert.equal(manifest.sha256, await sha256OfFile(result.page!.htmlPath!));
  } finally {
    server.closeAllConnections();
    await new Promise<void>((resolve) => server.close(() => resolve()));
    await rm(directory, { recursive: true, force: true });
  }
});
