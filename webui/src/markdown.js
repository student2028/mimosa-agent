/**
 * Markdown module — Configure marked.js and provide renderMarkdown().
 *
 * Depends on global `marked` and `hljs` (loaded via CDN in index.html).
 */

// Configure marked.js if available
if (typeof marked !== "undefined") {
  marked.setOptions({
    breaks: false,
    gfm: true,
  });

  const renderer = new marked.Renderer();

  renderer.link = function (href, title, text) {
    let finalHref = href;
    if (finalHref && finalHref.startsWith('/') && !finalHref.startsWith('/v1/') && !finalHref.startsWith('/api/')) {
      finalHref = `/v1/fs?path=${encodeURIComponent(finalHref)}`;
    }
    const titleAttr = title ? ` title="${title}"` : "";
    return `<a href="${finalHref}"${titleAttr} target="_blank" rel="noopener noreferrer">${text}</a>`;
  };

  renderer.image = function (href, title, text) {
    let finalHref = href;
    if (finalHref && finalHref.startsWith('/') && !finalHref.startsWith('/v1/') && !finalHref.startsWith('/api/')) {
      finalHref = `/v1/fs?path=${encodeURIComponent(finalHref)}`;
    }
    const titleAttr = title ? ` title="${title}"` : "";
    const alt = text || "";
    return `<img src="${finalHref}" alt="${alt}"${titleAttr} class="md-image" loading="lazy" />`;
  };

  renderer.code = function (code, lang, escaped) {
    const langLabel = lang || "";
    let highlighted = code;
    if (typeof hljs !== "undefined" && lang && hljs.getLanguage(lang)) {
      try { highlighted = hljs.highlight(code, { language: lang }).value; } catch (e) { /* fallback */ }
    } else if (typeof hljs !== "undefined") {
      try { highlighted = hljs.highlightAuto(code).value; } catch (e) { /* fallback */ }
    }
    return `<div class="code-block-wrapper">
      <div class="code-block-header"><span class="code-lang">${langLabel}</span><button class="code-copy-btn" onclick="navigator.clipboard.writeText(this.closest('.code-block-wrapper').querySelector('code').textContent).then(()=>this.textContent='✓ Copied').catch(()=>{});setTimeout(()=>this.textContent='Copy',1500)">Copy</button></div>
      <pre><code class="hljs${lang ? ` language-${lang}` : ''}">${highlighted}</code></pre>
    </div>`;
  };

  marked.use({ renderer });
}

/**
 * Render markdown text to HTML.
 * @param {string} text - Markdown source
 * @returns {string} HTML string
 */
export function renderMarkdown(text) {
  if (!text) return "";
  if (typeof marked === "undefined") return text;
  try {
    return marked.parse(text);
  } catch (e) {
    console.error("Markdown render error:", e);
    return text;
  }
}
