(function () {
  "use strict";

  document.addEventListener("DOMContentLoaded", function () {
    var picker = document.querySelector(".translation-link-picker");
    if (!picker) {
      return;
    }

    var input = document.getElementById("translation_search");
    var hidden = document.getElementById("translation_lemma_id");
    var results = document.getElementById("translation-search-results");
    if (!input || !hidden || !results) {
      return;
    }

    var searchUrl = picker.getAttribute("data-search-url");
    var languageId = picker.getAttribute("data-language-id");
    var languageDir = picker.getAttribute("data-language-dir") || "auto";
    var timer = null;
    var requestId = 0;

    function clearResults() {
      results.innerHTML = "";
      results.hidden = true;
    }

    function choose(word, lemmaId) {
      input.value = word;
      hidden.value = lemmaId;
      clearResults();
      input.focus();
    }

    function makeBadge(text) {
      var badge = document.createElement("span");
      badge.className = "badge translation-search-state";
      badge.textContent = text;
      return badge;
    }

    function render(items) {
      results.innerHTML = "";
      if (!items.length) {
        results.hidden = true;
        return;
      }

      items.forEach(function (item) {
        var li = document.createElement("li");
        var button = document.createElement("button");
        button.type = "button";
        button.className = "btn-light translation-search-result";

        var word = document.createElement("span");
        word.className = "translation-search-word";
        word.dir = languageDir;
        word.textContent = item.word;
        button.appendChild(word);

        if (item.gloss) {
          var gloss = document.createElement("span");
          gloss.className = "translation-search-gloss";
          gloss.textContent = " — " + item.gloss;
          button.appendChild(gloss);
        }

        if (item.state) {
          button.appendChild(makeBadge(item.state));
        }

        button.addEventListener("click", function () {
          choose(item.word, String(item.lemma_id));
        });

        li.appendChild(button);
        results.appendChild(li);
      });

      results.hidden = false;
    }

    function search() {
      var query = input.value.trim();
      hidden.value = "";
      if (query.length < 2) {
        clearResults();
        return;
      }

      var current = ++requestId;
      var url =
        searchUrl +
        "?q=" +
        encodeURIComponent(query) +
        "&language_id=" +
        encodeURIComponent(languageId);

      fetch(url, {
        credentials: "same-origin",
        headers: { Accept: "application/json" }
      })
        .then(function (response) {
          if (!response.ok) {
            throw new Error("translation search failed");
          }
          return response.json();
        })
        .then(function (data) {
          if (current === requestId) {
            render(data.results || []);
          }
        })
        .catch(function () {
          if (current === requestId) {
            clearResults();
          }
        });
    }

    input.addEventListener("input", function () {
      if (timer) {
        window.clearTimeout(timer);
      }
      timer = window.setTimeout(search, 200);
    });

    input.addEventListener("keydown", function (event) {
      if (event.key === "Escape") {
        clearResults();
        return;
      }
      if (event.key === "ArrowDown" && !results.hidden) {
        var first = results.querySelector("button");
        if (first) {
          event.preventDefault();
          first.focus();
        }
      }
    });

    results.addEventListener("keydown", function (event) {
      var buttons = Array.prototype.slice.call(
        results.querySelectorAll("button")
      );
      var index = buttons.indexOf(document.activeElement);
      if (index === -1) {
        return;
      }
      if (event.key === "ArrowDown" && buttons[index + 1]) {
        event.preventDefault();
        buttons[index + 1].focus();
      } else if (event.key === "ArrowUp") {
        event.preventDefault();
        if (buttons[index - 1]) {
          buttons[index - 1].focus();
        } else {
          input.focus();
        }
      } else if (event.key === "Escape") {
        clearResults();
        input.focus();
      }
    });

    document.addEventListener("click", function (event) {
      if (!picker.contains(event.target)) {
        clearResults();
      }
    });
  });
})();
