// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
// SPDX-License-Identifier: Apache-2.0

import MarkdownIt from "markdown-it";
import { h } from "vue";
import type { VNodeChild } from "vue";
import type { Translate } from "./model.ts";
import type { ContentBlock } from "./types.ts";

const markdown = new MarkdownIt({ html: false, linkify: true, breaks: true });
const baseUrl = new URL("https://chat.ghrah.invalid/");
const linkProtocols = new Set(["http:", "https:", "mailto:", "tel:"]);
markdown.validateLink = (input) => {
  try {
    return linkProtocols.has(new URL(input.trim(), baseUrl).protocol);
  } catch {
    return false;
  }
};

function resourceUrl(input: string | undefined): string | undefined {
  if (!input) return undefined;
  try {
    const protocol = new URL(input, baseUrl).protocol;
    if (protocol === "http:" || protocol === "https:") return input;
  } catch {
    return undefined;
  }
  return undefined;
}

function paragraph(text: string) {
  return h("div", { class: "markdown-body", innerHTML: markdown.render(text) });
}

function blockContent(block: ContentBlock, t: Translate): VNodeChild {
  switch (block.type) {
    case "text":
      return paragraph(block.text);
    case "reasoning":
      return h("details", { class: "block-reasoning" }, [
        h("summary", t("chat.reasoning") + (block.incomplete ? "…" : "")),
        h("pre", block.reasoning),
      ]);
    case "image":
      return h("img", {
        src:
          resourceUrl(block.url) ??
          (block.base64
            ? `data:${block.mime_type ?? "image/png"};base64,${block.base64}`
            : undefined),
        alt: "image",
      });
    case "audio":
      return h("audio", {
        src: `data:${block.mime_type};base64,${block.data}`,
        controls: true,
      });
    case "file": {
      const filename = block.filename ?? "file";
      const source =
        resourceUrl(block.url) ??
        (block.base64
          ? `data:${block.mime_type ?? "application/octet-stream"};base64,${block.base64}`
          : undefined);
      return h("a", { href: source, download: filename }, `📎 ${filename}`);
    }
    case "video": {
      const source = resourceUrl(block.url);
      const poster = resourceUrl(block.poster);
      const name = block.filename ?? t("chat.video");
      return source
        ? h("video", {
            src: source,
            poster,
            controls: true,
            preload: "metadata",
          })
        : h("div", { class: "block-video-fallback" }, [
            poster && h("img", { src: poster, alt: name }),
            h(
              "span",
              { class: "block-video-error" },
              t("chat.videoUnavailable", { name }),
            ),
          ]);
    }
    case "tool_call":
      return h("details", { class: "block-tool" }, [
        h("summary", `🔧 ${block.name}`),
        h("pre", block.arguments),
      ]);
    case "tool_result":
      return h("details", { class: "block-tool" }, [
        h(
          "summary",
          { class: { "block-error": !block.success } },
          `↳ ${block.name ?? block.tool_call_id}${block.success ? "" : t("chat.failed")}`,
        ),
        h("pre", block.content),
        block.error && h("pre", { class: "block-error" }, block.error),
      ]);
    case "error":
      return h(
        "div",
        { class: "block-error" },
        `${block.error_type}: ${block.message}`,
      );
  }
}

export function entryContent(
  t: Translate,
  content: string,
  blocks?: readonly ContentBlock[],
  attributes = {},
) {
  return h(
    "div",
    {
      ...attributes,
      class: ["room-entry-content", "class" in attributes && attributes.class],
    },
    blocks?.length
      ? blocks.map((block, index) =>
          h(
            "div",
            { key: index, class: ["entry-block", `block-${block.type}`] },
            [blockContent(block, t)],
          ),
        )
      : [paragraph(content)],
  );
}
