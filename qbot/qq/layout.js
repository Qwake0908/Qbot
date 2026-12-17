async ({height, limit, truncated, images}) => {
  const main = document.querySelector("main");
  const article = document.querySelector("article");
  const footer = document.querySelector("footer");
  // Avoid a second number when the model already supplied one.
  for (const heading of article.querySelectorAll("h2, .公文版 article > ul > li")) {
    if (heading.matches("h2") && heading.textContent.length > 13) {
      heading.classList.add("long");
    }
    if (/^\s*(?:[（(]?[〇零一二三四五六七八九十百\d]+[）)、.．:：\s]|第[一二三四五六七八九十百\d]+[章节部分])/.test(heading.textContent)) {
      heading.classList.add("numbered");
    }
  }
  for (const strong of article.querySelectorAll("strong")) {
    if (strong.textContent.length <= 8) strong.style.whiteSpace = "nowrap";
  }
  await Promise.all([...article.querySelectorAll(".picture")].map(async node => {
    const src = images[node.dataset.picture];
    if (!src) return;
    const img = new Image();
    img.src = src;
    try {
      await img.decode();
      node.firstElementChild.replaceWith(img);
    } catch {
      // Leave the fallback and caption in place.
    }
  }));
  // Keep invalid TeX readable and let the rest of the card render normally.
  for (const [i, node] of article.querySelectorAll(".tex").entries()) {
    const tex = node.textContent;
    node.dataset.source = tex;
    const displayMode = node.classList.contains("display");
    const fallback = () => {
      node.classList.add("literal");
      node.textContent = tex;
    };
    if (i >= 128 || tex.length > 2048) {
      fallback();
      continue;
    }
    try {
      window.katex.render(tex, node, {
        displayMode, output: "html", trust: false, strict: "ignore",
        throwOnError: true, maxExpand: 250, maxSize: 8
      });
    } catch {
      fallback();
    }
  }
  // Force layout before waiting so the browser requests every font in use.
  void article.offsetHeight;
  await document.fonts.ready;
  for (const node of article.querySelectorAll(".tex:not(.literal)")) {
    const formula = node.querySelector(".katex");
    const style = getComputedStyle(node);
    const available = node.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
    if (formula.scrollWidth > available) {
      const ratio = available / formula.scrollWidth;
      if (ratio < 0.57) {
        node.classList.add("literal");
        node.textContent = node.dataset.source;
      } else {
        formula.style.fontSize = parseFloat(getComputedStyle(formula).fontSize) * ratio * 0.99 + "px";
      }
    }
  }
  // Chromium fragments the article into horizontal columns at line boundaries.
  // A separate viewport reveals each column while keeping headers out of the flow.
  const width = main.clientWidth;
  const room = Math.floor(height - main.offsetTop - footer.offsetHeight - 2);
  article.style.height = room + "px";
  const bounds = article.getBoundingClientRect();
  const range = document.createRange();
  range.selectNodeContents(article);
  const bottoms = [];
  for (const rect of range.getClientRects()) {
    if (!rect.height || !rect.width) continue;
    const index = Math.max(0, Math.floor((rect.left - bounds.left + 0.5) / width));
    if (index > limit) continue;
    bottoms[index] = Math.max(bottoms[index] || 0, rect.bottom - bounds.top);
  }
  const count = Math.min(limit, Math.max(1, bottoms.length));
  window.showPage = index => {
    main.style.height = Math.min(room, Math.ceil(bottoms[index] || room) + 6) + "px";
    article.style.transform = "translateX(" + (-width * index) + "px)";
    let label = count > 1 ? (index + 1) + "  /  " + count : "";
    if (index === count - 1 && (truncated || bottoms.length > limit)) {
      label = "内容过长，仅展示部分。可指定章节继续查看。";
    }
    footer.querySelector("span").textContent = label;
    return Math.ceil(footer.getBoundingClientRect().bottom);
  };
  return count;
}
