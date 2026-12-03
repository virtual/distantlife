(() => {
  const panel = document.querySelector("[data-duplicate-search-url]");
  if (!panel) {
    return;
  }

  const input = document.getElementById("lemma_value");
  const language = document.getElementById("language_id");
  const results = panel.querySelector("[data-duplicate-results]");
  if (!input || !language || !results) {
    return;
  }

  const searchUrl = panel.dataset.duplicateSearchUrl;
  let timer = null;
  let requestId = 0;

  const clear = () => {
    results.replaceChildren();
    results.hidden = true;
  };

  const render = (items) => {
    results.replaceChildren();
    if (!items.length) {
      results.hidden = true;
      return;
    }

    for (const item of items) {
      const row = document.createElement("li");
      const link = document.createElement("a");
      link.href = `/admin/vocabulary/edit/${item.lemma_id}/`;
      link.textContent = item.word || "";
      row.appendChild(link);

      const meta = document.createElement("span");
      meta.className = "admin-duplicate-meta";
      const details = [];
      if (item.gloss) {
        details.push(item.gloss);
      }
      if (item.state) {
        details.push(item.state);
      }
      if (details.length) {
        meta.textContent = ` — ${details.join(" · ")}`;
      }
      row.appendChild(meta);
      results.appendChild(row);
    }

    results.hidden = false;
  };

  const check = async () => {
    const query = input.value.trim();
    const languageId = language.value;
    if (query.length < 2 || !languageId) {
      clear();
      return;
    }

    const current = ++requestId;
    try {
      const response = await fetch(
        `${searchUrl}?q=${encodeURIComponent(query)}&language_id=${encodeURIComponent(languageId)}`,
        { headers: { Accept: "application/json" } },
      );
      if (!response.ok) {
        if (current === requestId) {
          clear();
        }
        return;
      }

      const data = await response.json();
      if (current !== requestId) {
        return;
      }
      render(Array.isArray(data.results) ? data.results : []);
    } catch (error) {
      if (current === requestId) {
        clear();
      }
    }
  };

  const schedule = () => {
    clearTimeout(timer);
    timer = setTimeout(check, 250);
  };

  input.addEventListener("input", schedule);
  language.addEventListener("change", schedule);
})();
