import path from "node:path";
import { crc32, inflateRawSync } from "node:zlib";

interface ZipEntry {
  offset: number;
  compressedSize: number;
  size: number;
  method: number;
  checksum: number;
  flags: number;
}

function safeInteger(value: bigint): number {
  if (value > BigInt(Number.MAX_SAFE_INTEGER))
    throw new Error("Archive offset exceeds the supported file size.");
  return Number(value);
}

function readZipDirectory(bytes: Buffer): Map<string, ZipEntry> {
  let end = -1;
  for (
    let offset = bytes.length - 22;
    offset >= Math.max(0, bytes.length - 65_557);
    offset--
  ) {
    if (
      bytes.readUInt32LE(offset) === 0x06054b50 &&
      offset + 22 + bytes.readUInt16LE(offset + 20) === bytes.length
    ) {
      end = offset;
      break;
    }
  }
  if (end < 0)
    throw new Error(
      "ZIP end-of-central-directory record is missing or truncated.",
    );
  if (bytes.readUInt16LE(end + 4) !== 0 || bytes.readUInt16LE(end + 6) !== 0)
    throw new Error("Multi-disk ZIP archives are unsupported.");
  let count = bytes.readUInt16LE(end + 10);
  let directorySize = bytes.readUInt32LE(end + 12);
  let directoryOffset = bytes.readUInt32LE(end + 16);
  if (
    count === 0xffff ||
    directorySize === 0xffffffff ||
    directoryOffset === 0xffffffff
  ) {
    const locator = end - 20;
    if (locator < 0 || bytes.readUInt32LE(locator) !== 0x07064b50)
      throw new Error("ZIP64 locator is missing.");
    const record = safeInteger(bytes.readBigUInt64LE(locator + 8));
    if (record + 56 > locator || bytes.readUInt32LE(record) !== 0x06064b50)
      throw new Error("ZIP64 directory record is invalid.");
    if (
      bytes.readUInt32LE(record + 16) !== 0 ||
      bytes.readUInt32LE(record + 20) !== 0
    )
      throw new Error("Multi-disk ZIP archives are unsupported.");
    count = safeInteger(bytes.readBigUInt64LE(record + 32));
    directorySize = safeInteger(bytes.readBigUInt64LE(record + 40));
    directoryOffset = safeInteger(bytes.readBigUInt64LE(record + 48));
  }
  const directoryEnd = directoryOffset + directorySize;
  if (directoryEnd > end || count > Math.floor(directorySize / 46))
    throw new Error("ZIP central directory is incomplete.");
  const entries = new Map<string, ZipEntry>();
  let offset = directoryOffset;
  for (let index = 0; index < count; index++) {
    if (offset + 46 > directoryEnd || bytes.readUInt32LE(offset) !== 0x02014b50)
      throw new Error("ZIP central directory entry is invalid.");
    const nameLength = bytes.readUInt16LE(offset + 28);
    const extraLength = bytes.readUInt16LE(offset + 30);
    const commentLength = bytes.readUInt16LE(offset + 32);
    const next = offset + 46 + nameLength + extraLength + commentLength;
    if (next > directoryEnd)
      throw new Error("ZIP central directory entry is truncated.");
    let size = bytes.readUInt32LE(offset + 24);
    let compressedSize = bytes.readUInt32LE(offset + 20);
    let localOffset = bytes.readUInt32LE(offset + 42);
    const extraEnd = offset + 46 + nameLength + extraLength;
    if (
      size === 0xffffffff ||
      compressedSize === 0xffffffff ||
      localOffset === 0xffffffff
    ) {
      let extra = offset + 46 + nameLength;
      let found = false;
      while (extra + 4 <= extraEnd) {
        const kind = bytes.readUInt16LE(extra);
        const length = bytes.readUInt16LE(extra + 2);
        if (extra + 4 + length > extraEnd)
          throw new Error("ZIP extra field is truncated.");
        if (kind === 1) {
          let cursor = extra + 4;
          const readSize = () => {
            if (cursor + 8 > extra + 4 + length)
              throw new Error("ZIP64 size field is truncated.");
            const value = safeInteger(bytes.readBigUInt64LE(cursor));
            cursor += 8;
            return value;
          };
          if (size === 0xffffffff) size = readSize();
          if (compressedSize === 0xffffffff) compressedSize = readSize();
          if (localOffset === 0xffffffff) localOffset = readSize();
          found = true;
          break;
        }
        extra += 4 + length;
      }
      if (!found) throw new Error("ZIP64 entry lacks its size fields.");
    }
    if (
      localOffset + 30 > directoryOffset ||
      bytes.readUInt32LE(localOffset) !== 0x04034b50
    )
      throw new Error("ZIP local file header is missing.");
    const localNameLength = bytes.readUInt16LE(localOffset + 26);
    const localExtraLength = bytes.readUInt16LE(localOffset + 28);
    const dataOffset = localOffset + 30 + localNameLength + localExtraLength;
    if (dataOffset + compressedSize > directoryOffset)
      throw new Error("ZIP file data is truncated.");
    const name = bytes
      .subarray(offset + 46, offset + 46 + nameLength)
      .toString("utf8");
    if (
      !bytes
        .subarray(localOffset + 30, localOffset + 30 + localNameLength)
        .equals(bytes.subarray(offset + 46, offset + 46 + nameLength))
    )
      throw new Error("ZIP entry names disagree.");
    entries.set(name, {
      offset: dataOffset,
      compressedSize,
      size,
      method: bytes.readUInt16LE(offset + 10),
      checksum: bytes.readUInt32LE(offset + 16),
      flags: bytes.readUInt16LE(offset + 8),
    });
    offset = next;
  }
  if (offset !== directoryEnd)
    throw new Error("ZIP central directory size is inconsistent.");
  return entries;
}

function readZipPart(
  bytes: Buffer,
  entries: Map<string, ZipEntry>,
  name: string,
): string {
  const entry = entries.get(name);
  if (!entry) throw new Error(`Document package is missing ${name}.`);
  // Bound decompression while checking the package's XML parts.
  const maxPartBytes = 64 * 1024 * 1024;
  if (entry.size > maxPartBytes || (entry.flags & 1) !== 0)
    throw new Error(
      `Document part ${name} is encrypted or exceeds the inspection limit.`,
    );
  const compressed = bytes.subarray(
    entry.offset,
    entry.offset + entry.compressedSize,
  );
  let content: Buffer;
  if (entry.method === 0) content = compressed;
  else if (entry.method === 8)
    content = inflateRawSync(compressed, { maxOutputLength: maxPartBytes });
  else
    throw new Error(`Document part ${name} uses unsupported ZIP compression.`);
  if (content.length !== entry.size || crc32(content) !== entry.checksum)
    throw new Error(`Document part ${name} failed its size or checksum check.`);
  return content.toString("utf8");
}

function attribute(tag: string, name: string): string | undefined {
  return new RegExp(`(?:^|\\s)${name}\\s*=\\s*(?:"([^"]*)"|'([^']*)')`)
    .exec(tag)
    ?.slice(1)
    .find((value) => value !== undefined);
}

function hasXmlRoot(
  xml: string,
  localName: string,
  namespaces: string[],
): boolean {
  const content = xml
    .replace(/^\uFEFF/, "")
    .replace(/<\?xml[\s\S]*?\?>|<!--[\s\S]*?-->/g, "")
    .trim();
  const root = /^<([\w:.-]+)(?:\s[^>]*)?(\/?)>/.exec(content);
  if (!root || root[1]!.split(":").pop() !== localName) return false;
  const prefix = root[1]!.includes(":") ? root[1]!.split(":")[0] : null;
  if (
    !namespaces.includes(
      attribute(root[0], prefix ? `xmlns:${prefix}` : "xmlns") ?? "",
    )
  )
    return false;
  if (root[0].endsWith("/>")) return content.length === root[0].length;
  const name = root[1]!.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return new RegExp(`</${name}\\s*>\\s*$`).test(content);
}

/** Identify Office containers from their package parts instead of their filename. */
export function inspectZipFormat(input: Uint8Array): string {
  const bytes = Buffer.from(input.buffer, input.byteOffset, input.byteLength);
  const entries = readZipDirectory(bytes);
  if (
    entries.has("mimetype") &&
    entries.has("content.xml") &&
    entries.has("META-INF/manifest.xml")
  ) {
    const mime = readZipPart(bytes, entries, "mimetype").trim();
    if (
      mime === "application/vnd.oasis.opendocument.spreadsheet" ||
      mime === "application/vnd.oasis.opendocument.text"
    ) {
      if (
        !hasXmlRoot(
          readZipPart(bytes, entries, "content.xml"),
          "document-content",
          ["urn:oasis:names:tc:opendocument:xmlns:office:1.0"],
        ) ||
        !hasXmlRoot(
          readZipPart(bytes, entries, "META-INF/manifest.xml"),
          "manifest",
          ["urn:oasis:names:tc:opendocument:xmlns:manifest:1.0"],
        )
      )
        throw new Error("OpenDocument package XML is invalid.");
      return mime.endsWith(".spreadsheet") ? "ods" : "odt";
    }
  }
  if (!entries.has("[Content_Types].xml") || !entries.has("_rels/.rels"))
    return "zip";
  const types = readZipPart(bytes, entries, "[Content_Types].xml");
  const relationships = readZipPart(bytes, entries, "_rels/.rels");
  if (
    !hasXmlRoot(types, "Types", [
      "http://schemas.openxmlformats.org/package/2006/content-types",
    ]) ||
    !hasXmlRoot(relationships, "Relationships", [
      "http://schemas.openxmlformats.org/package/2006/relationships",
      "http://purl.oclc.org/ooxml/package/relationships",
    ])
  )
    throw new Error("Office package metadata is not valid XML.");
  const relationship = [
    ...relationships.matchAll(/<(?:[\w.-]+:)?Relationship\b[^>]*>/g),
  ].find(
    (match) =>
      attribute(match[0], "Type")?.endsWith("/officeDocument") &&
      attribute(match[0], "TargetMode") !== "External",
  );
  const target = relationship
    ? attribute(relationship[0], "Target")
    : undefined;
  if (!target) return "zip";
  const part = path.posix.normalize(target.replace(/^\//, ""));
  const override = [...types.matchAll(/<(?:[\w.-]+:)?Override\b[^>]*>/g)].find(
    (match) => attribute(match[0], "PartName") === `/${part}`,
  );
  const contentType = override
    ? attribute(override[0], "ContentType")
    : undefined;
  const formats: Record<
    string,
    { format: string; root: string; namespace: string }
  > = {
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml":
      { format: "xlsx", root: "workbook", namespace: "spreadsheetml" },
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml":
      { format: "docx", root: "document", namespace: "wordprocessingml" },
    "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml":
      { format: "pptx", root: "presentation", namespace: "presentationml" },
  };
  const format = contentType ? formats[contentType] : undefined;
  if (!format) return "zip";
  if (
    !hasXmlRoot(readZipPart(bytes, entries, part), format.root, [
      `http://schemas.openxmlformats.org/${format.namespace}/2006/main`,
      `http://purl.oclc.org/ooxml/${format.namespace}/main`,
    ])
  )
    throw new Error(
      `Office package main part is not a ${format.root} document.`,
    );
  return format.format;
}

/** Read root-storage stream names to distinguish legacy XLS, DOC and PPT files. */
export function inspectOleFormat(input: Uint8Array): string {
  const bytes = Buffer.from(input.buffer, input.byteOffset, input.byteLength);
  if (bytes.length < 512 || bytes.readUInt16LE(28) !== 0xfffe)
    throw new Error("OLE header is truncated or invalid.");
  const version = bytes.readUInt16LE(26);
  const shift = bytes.readUInt16LE(30);
  if (!((version === 3 && shift === 9) || (version === 4 && shift === 12)))
    throw new Error("OLE sector version is invalid.");
  const sectorSize = 2 ** shift;
  const sectorCount = Math.floor(bytes.length / sectorSize) - 1;
  const sector = (id: number) => {
    if (id >= sectorCount) throw new Error("OLE sector is outside the file.");
    return bytes.subarray((id + 1) * sectorSize, (id + 2) * sectorSize);
  };
  const fatSectors: number[] = [];
  const fatCount = bytes.readUInt32LE(44);
  for (let index = 0; index < 109 && fatSectors.length < fatCount; index++) {
    const id = bytes.readUInt32LE(76 + index * 4);
    if (id !== 0xffffffff) fatSectors.push(id);
  }
  let difat = bytes.readUInt32LE(68);
  const difatCount = bytes.readUInt32LE(72);
  if (difatCount > sectorCount || fatCount > sectorCount)
    throw new Error("OLE allocation table counts are invalid.");
  for (let index = 0; index < difatCount; index++) {
    const data = sector(difat);
    for (
      let offset = 0;
      offset < sectorSize - 4 && fatSectors.length < fatCount;
      offset += 4
    ) {
      const id = data.readUInt32LE(offset);
      if (id !== 0xffffffff) fatSectors.push(id);
    }
    difat = data.readUInt32LE(sectorSize - 4);
  }
  if (fatSectors.length !== fatCount)
    throw new Error("OLE allocation table is incomplete.");
  const entries: Array<{
    name: string;
    type: number;
    left: number;
    right: number;
    child: number;
  }> = [];
  const visited = new Set<number>();
  let directory = bytes.readUInt32LE(48);
  while (directory !== 0xfffffffe) {
    if (visited.has(directory))
      throw new Error("OLE directory chain is cyclic.");
    visited.add(directory);
    const data = sector(directory);
    for (let offset = 0; offset < sectorSize; offset += 128) {
      const length = data.readUInt16LE(offset + 64);
      if (length > 64 || length % 2 !== 0)
        throw new Error("OLE directory name is invalid.");
      entries.push({
        name: data
          .subarray(offset, offset + Math.max(0, length - 2))
          .toString("utf16le"),
        type: data[offset + 66]!,
        left: data.readUInt32LE(offset + 68),
        right: data.readUInt32LE(offset + 72),
        child: data.readUInt32LE(offset + 76),
      });
    }
    const fat = fatSectors[Math.floor(directory / (sectorSize / 4))];
    if (fat === undefined)
      throw new Error("OLE directory allocation is missing.");
    directory = sector(fat).readUInt32LE((directory % (sectorSize / 4)) * 4);
  }
  if (entries[0]?.type !== 5) throw new Error("OLE root storage is missing.");
  const rootStreams = new Set<string>();
  const pending = [entries[0].child];
  const seen = new Set<number>();
  while (pending.length > 0) {
    const id = pending.pop()!;
    if (id === 0xffffffff) continue;
    if (seen.has(id) || !entries[id])
      throw new Error("OLE root directory tree is invalid.");
    seen.add(id);
    const entry = entries[id]!;
    if (entry.type === 2) rootStreams.add(entry.name.toLowerCase());
    pending.push(entry.left, entry.right);
  }
  if (rootStreams.has("workbook") || rootStreams.has("book")) return "xls";
  if (rootStreams.has("worddocument")) return "doc";
  if (rootStreams.has("powerpoint document")) return "ppt";
  return "ole2";
}
