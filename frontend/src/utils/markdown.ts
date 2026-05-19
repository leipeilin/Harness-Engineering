import MarkdownIt from "markdown-it";
import hljs from "highlight.js/lib/common";

function highlight(str: string, lang: string): string {
  if (lang && hljs.getLanguage(lang)) {
    try {
      return (
        '<pre class="hljs"><code>' +
        hljs.highlight(str, { language: lang, ignoreIllegals: true }).value +
        "</code></pre>"
      );
    } catch {
      /* fallthrough */
    }
  }
  return '<pre class="hljs"><code>' + escapeHtml(str) + "</code></pre>";
}

function escapeHtml(s: string): string {
  return s
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

const md: MarkdownIt = new MarkdownIt({
  html: false,
  linkify: true,
  breaks: true,
  highlight,
});

// 让 link 在新标签打开
const defaultLinkOpen =
  md.renderer.rules.link_open ||
  function (tokens, idx, options, _env, self) {
    return self.renderToken(tokens, idx, options);
  };
md.renderer.rules.link_open = function (tokens, idx, options, env, self) {
  const aIndex = tokens[idx].attrIndex("target");
  if (aIndex < 0) tokens[idx].attrPush(["target", "_blank"]);
  else tokens[idx].attrs![aIndex][1] = "_blank";
  const rIndex = tokens[idx].attrIndex("rel");
  if (rIndex < 0) tokens[idx].attrPush(["rel", "noopener noreferrer"]);
  else tokens[idx].attrs![rIndex][1] = "noopener noreferrer";
  return defaultLinkOpen(tokens, idx, options, env, self);
};

export function renderMarkdown(src: string): string {
  if (!src) return "";
  return md.render(src);
}
