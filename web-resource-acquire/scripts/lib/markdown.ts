import { evidenceUrl } from "./transport.ts";

function decodeEntities(input: string): string {
  return input
    .replace(/&amp;/gi, "&")
    .replace(/&lt;/gi, "<")
    .replace(/&gt;/gi, ">")
    .replace(/&quot;/gi, '"')
    .replace(/&#39;|&apos;/gi, "'")
    .replace(/&nbsp;/gi, " ")
    .replace(/&#(\d+);/g, (_m, dec) => {
      const code = Number(dec);
      return Number.isSafeInteger(code) && code > 0 && code <= 0x10ffff
        ? String.fromCodePoint(code)
        : " ";
    })
    .replace(/&#x([0-9a-f]+);/gi, (_m, hex) => {
      const code = parseInt(hex, 16);
      return Number.isSafeInteger(code) && code > 0 && code <= 0x10ffff
        ? String.fromCodePoint(code)
        : " ";
    });
}

function stripInvisibleUnicode(text: string): string {
  return text.replace(/[\u200B-\u200F\u202A-\u202E\u2060-\u206F\uFEFF]/gu, "");
}

function hasHiddenStyle(attrStr: string): boolean {
  const styleMatch = attrStr.match(/\bstyle\s*=\s*(?:"([^"]*)"|'([^']*)')/i);
  const style = (styleMatch?.[1] ?? styleMatch?.[2] ?? "").toLowerCase();
  if (!style) return false;
  return (
    /(?:^|;)\s*display\s*:\s*none\b/.test(style) ||
    /(?:^|;)\s*visibility\s*:\s*hidden\b/.test(style) ||
    /(?:^|;)\s*opacity\s*:\s*0(?:\.0+)?\s*(?:;|$)/.test(style) ||
    /(?:^|;)\s*font-size\s*:\s*0(?:px|pt|em|rem|%)?\s*(?:;|$)/.test(style)
  );
}

/**
 * Remove balanced tag blocks whose opening tag matches `shouldStripAttrs`.
 */
function removeConditionalTagBlocks(
  html: string,
  tagNames: string[],
  shouldStripAttrs: (attrs: string) => boolean,
): { html: string; count: number } {
  const namePattern = tagNames.join("|");
  const openRe = new RegExp(`<(${namePattern})\\b([^>]*)>`, "gi");
  let out = html;
  let count = 0;

  // Iterate until stable so nested blocks are safely pruned.
  for (let pass = 0; pass < 4; pass++) {
    let changed = false;
    openRe.lastIndex = 0;
    let result = "";
    let cursor = 0;
    let match: RegExpExecArray | null;

    while ((match = openRe.exec(out)) !== null) {
      if (match.index < cursor) continue;
      const tag = match[1]!.toLowerCase();
      const attrs = match[2] ?? "";
      if (!shouldStripAttrs(attrs)) continue;

      // Scan forward matching nested <tag> ... </tag>
      const tagScan = new RegExp(`<(\\/?)${tag}\\b[^>]*>`, "gi");
      tagScan.lastIndex = match.index + match[0].length;
      let depth = 1;
      let endIdx = -1;
      let innerMatch: RegExpExecArray | null;
      while ((innerMatch = tagScan.exec(out)) !== null) {
        if (innerMatch[1] === "/") {
          depth -= 1;
          if (depth === 0) {
            endIdx = innerMatch.index + innerMatch[0].length;
            break;
          }
        } else {
          depth += 1;
        }
      }

      if (endIdx !== -1) {
        result += out.slice(cursor, match.index) + " ";
        cursor = endIdx;
        openRe.lastIndex = endIdx;
        count += 1;
        changed = true;
      }
    }

    if (!changed) break;
    result += out.slice(cursor);
    out = result;
  }

  return { html: out, count };
}

function visibleTextRoughLength(html: string): number {
  return decodeEntities(
    html
      .replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, " ")
      .replace(/<style\b[^>]*>[\s\S]*?<\/style>/gi, " ")
      .replace(/<[^>]+>/g, " "),
  )
    .replace(/\s+/g, " ")
    .trim().length;
}

/**
 * Strip prompt-injection vectors (comments, scripts, hidden DOM nodes) and navigation chrome.
 */
export function sanitizeHtmlForAi(html: string): {
  cleanedHtml: string;
  strippedBlocks: number;
} {
  let cleaned = html;
  let strippedBlocks = 0;

  const patterns: RegExp[] = [
    /<!--[\s\S]*?-->/g,
    /<script\b[^>]*>[\s\S]*?<\/script>/gi,
    /<style\b[^>]*>[\s\S]*?<\/style>/gi,
    /<noscript\b[^>]*>[\s\S]*?<\/noscript>/gi,
    /<template\b[^>]*>[\s\S]*?<\/template>/gi,
    /<svg\b[^>]*>[\s\S]*?<\/svg>/gi,
    /<iframe\b[^>]*>[\s\S]*?<\/iframe>/gi,
    /<canvas\b[^>]*>[\s\S]*?<\/canvas>/gi,
    /<object\b[^>]*>[\s\S]*?<\/object>/gi,
    /<embed\b[^>]*>/gi,
  ];

  for (const re of patterns) {
    cleaned = cleaned.replace(re, () => {
      strippedBlocks += 1;
      return " ";
    });
  }

  // Strip elements hidden via HTML hidden attribute, aria-hidden="true", or inline hiding styles.
  const hiddenRemoval = removeConditionalTagBlocks(
    cleaned,
    ["div", "span", "p", "section", "aside", "nav", "ul", "ol", "li", "table", "header", "footer", "article"],
    (attrs) =>
      /(?:^|\s)hidden(?:\s*=|\s|\/|$)/i.test(attrs) ||
      /(?:^|\s)aria-hidden\s*=\s*(?:"true"|'true'|true)(?=\s|\/|$)/i.test(attrs) ||
      hasHiddenStyle(attrs),
  );
  cleaned = hiddenRemoval.html;
  strippedBlocks += hiddenRemoval.count;

  // Strip nav/footer/aside boilerplate unconditionally.
  const chromeRemoval = removeConditionalTagBlocks(
    cleaned,
    ["nav", "footer", "aside"],
    () => true,
  );
  cleaned = chromeRemoval.html;
  strippedBlocks += chromeRemoval.count;

  // Focus onto <main> or <article> when a substantial main content block exists.
  const mainMatch = cleaned.match(/<main\b[^>]*>([\s\S]*?)<\/main>/i);
  const articleMatch = cleaned.match(/<article\b[^>]*>([\s\S]*?)<\/article>/i);
  if (mainMatch?.[1] && visibleTextRoughLength(mainMatch[1]) >= 120) {
    cleaned = mainMatch[1];
  } else if (articleMatch?.[1] && visibleTextRoughLength(articleMatch[1]) >= 120) {
    cleaned = articleMatch[1];
  } else {
    const hdr = removeConditionalTagBlocks(cleaned, ["header"], () => true);
    cleaned = hdr.html;
    strippedBlocks += hdr.count;
  }

  return { cleanedHtml: cleaned, strippedBlocks };
}

function inlineHtmlToMarkdown(fragment: string, baseUrl: string): string {
  let s = fragment;
  s = s.replace(/<br\s*\/?>/gi, "  \n");
  s = s.replace(/<a\b([^>]*)>([\s\S]*?)<\/a>/gi, (_m, attrs, inner) => {
    const label = decodeEntities(inner.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim());
    const hrefMatch = attrs.match(/\bhref\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))/i);
    const rawHref = (hrefMatch?.[1] ?? hrefMatch?.[2] ?? hrefMatch?.[3] ?? "").trim();
    if (!rawHref || rawHref.startsWith("javascript:") || rawHref.startsWith("#")) {
      return label;
    }
    let abs: string;
    try {
      abs = evidenceUrl(new URL(decodeEntities(rawHref), baseUrl).toString());
    } catch {
      return label;
    }
    if (!abs) return label;
    return label ? `[${label}](${abs})` : abs;
  });
  s = s.replace(/<(?:strong|b)\b[^>]*>([\s\S]*?)<\/(?:strong|b)>/gi, (_m, inner) => {
    const txt = decodeEntities(inner.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim());
    return txt ? `**${txt}**` : "";
  });
  s = s.replace(/<(?:em|i)\b[^>]*>([\s\S]*?)<\/(?:em|i)>/gi, (_m, inner) => {
    const txt = decodeEntities(inner.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim());
    return txt ? `*${txt}*` : "";
  });
  s = s.replace(/<code\b[^>]*>([\s\S]*?)<\/code>/gi, (_m, inner) => {
    const txt = decodeEntities(inner.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim());
    return txt ? `\`${txt}\`` : "";
  });
  s = s.replace(/<[^>]+>/g, " ");
  return decodeEntities(s).replace(/[ \t\r]+/g, " ").trim();
}

function convertTablesToMarkdown(html: string, baseUrl: string): string {
  return html.replace(/<table\b[^>]*>([\s\S]*?)<\/table>/gi, (_m, tableInner) => {
    const rows: string[][] = [];
    const trRe = /<tr\b[^>]*>([\s\S]*?)<\/tr>/gi;
    let trMatch: RegExpExecArray | null;
    while ((trMatch = trRe.exec(tableInner)) !== null) {
      const cells: string[] = [];
      const cellRe = /<(t[hd])\b[^>]*>([\s\S]*?)<\/\1>/gi;
      let cellMatch: RegExpExecArray | null;
      while ((cellMatch = cellRe.exec(trMatch[1]!)) !== null) {
        const cellText = inlineHtmlToMarkdown(cellMatch[2]!, baseUrl).replace(/\|/g, "\\|").replace(/\n+/g, " ");
        cells.push(cellText);
      }
      if (cells.length > 0) rows.push(cells);
    }
    if (rows.length === 0) return "\n";
    const width = Math.max(...rows.map((r) => r.length));
    const padded = rows.map((r) => [...r, ...Array(Math.max(0, width - r.length)).fill("")]);
    const header = `| ${padded[0]!.join(" | ")} |`;
    const sep = `| ${Array(width).fill("---").join(" | ")} |`;
    const body = padded.slice(1).map((r) => `| ${r.join(" | ")} |`);
    return `\n\n${[header, sep, ...body].join("\n")}\n\n`;
  });
}

/**
 * Convert HTML into sanitized, LLM-ready Markdown and clean plain text.
 */
export function htmlToCleanMarkdown(
  html: string,
  baseUrl: string,
  options?: { title?: string; aiTargeted?: boolean },
): { markdown: string; text: string; strippedBlocks: number } {
  const { cleanedHtml, strippedBlocks } = sanitizeHtmlForAi(html);
  let md = cleanedHtml;

  md = md.replace(/<pre\b[^>]*>([\s\S]*?)<\/pre>/gi, (_m, inner) => {
    const code = decodeEntities(inner.replace(/<[^>]+>/g, "")).trim();
    return code ? `\n\n\`\`\`\n${code}\n\`\`\`\n\n` : "\n";
  });

  md = convertTablesToMarkdown(md, baseUrl);

  for (let level = 1; level <= 6; level++) {
    const re = new RegExp(`<h${level}\\b[^>]*>([\\s\\S]*?)<\\/h${level}>`, "gi");
    md = md.replace(re, (_m, inner) => {
      const txt = inlineHtmlToMarkdown(inner, baseUrl);
      return txt ? `\n\n${"#".repeat(level)} ${txt}\n\n` : "\n";
    });
  }

  md = md.replace(/<li\b[^>]*>([\s\S]*?)<\/li>/gi, (_m, inner) => {
    const txt = inlineHtmlToMarkdown(inner, baseUrl);
    return txt ? `\n- ${txt}` : "";
  });

  md = md.replace(/<blockquote\b[^>]*>([\s\S]*?)<\/blockquote>/gi, (_m, inner) => {
    const txt = inlineHtmlToMarkdown(inner, baseUrl);
    return txt ? `\n\n> ${txt}\n\n` : "";
  });

  md = md.replace(/<\/?(?:p|div|section|article|ul|ol|header|hr)\b[^>]*>/gi, "\n");
  md = md.replace(/<a\b([^>]*)>([\s\S]*?)<\/a>/gi, (_m, attrs, inner) =>
    inlineHtmlToMarkdown(`<a ${attrs}>${inner}</a>`, baseUrl),
  );
  md = md.replace(/<(?:strong|b|em|i|code)\b[^>]*>[\s\S]*?<\/(?:strong|b|em|i|code)>/gi, (m) =>
    inlineHtmlToMarkdown(m, baseUrl),
  );
  md = md.replace(/<br\s*\/?>/gi, "\n");
  md = md.replace(/<[^>]+>/g, " ");
  md = decodeEntities(md);

  if (options?.aiTargeted) {
    md = stripInvisibleUnicode(md);
  }

  const lines = md
    .split("\n")
    .map((line) => line.replace(/[ \t\r]+/g, " ").trimEnd());
  const collapsed: string[] = [];
  let blankRun = 0;
  for (const line of lines) {
    if (line.trim() === "") {
      blankRun += 1;
      if (blankRun <= 1 && collapsed.length > 0) collapsed.push("");
    } else {
      blankRun = 0;
      collapsed.push(line.trim());
    }
  }
  while (collapsed.length > 0 && collapsed[collapsed.length - 1] === "") {
    collapsed.pop();
  }

  let markdownBody = collapsed.join("\n");
  const cleanTitle = options?.title ? stripInvisibleUnicode(options.title.trim()) : "";
  if (cleanTitle && !markdownBody.startsWith(`# ${cleanTitle}`)) {
    markdownBody = `# ${cleanTitle}\n\n${markdownBody}`;
  }

  const plainLines = decodeEntities(
    cleanedHtml
      .replace(/<\/(p|div|li|tr|h[1-6]|section|article|br)\s*>/gi, "\n")
      .replace(/<[^>]+>/g, " "),
  )
    .split("\n")
    .map((l) => (options?.aiTargeted ? stripInvisibleUnicode(l) : l).replace(/[ \t\r]+/g, " ").trim())
    .filter(Boolean);

  return {
    markdown: markdownBody.trim() + "\n",
    text: plainLines.join("\n"),
    strippedBlocks,
  };
}
