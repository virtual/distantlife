document.addEventListener("DOMContentLoaded", function () {
  document.querySelectorAll("[data-order-builder]").forEach(function (builder) {
    var bank = builder.querySelector("[data-order-bank]");
    var sentenceBox = builder.querySelector("[data-order-sentence]");
    var form = builder.closest("form");
    var hiddenInput = form ? form.querySelector("[data-order-input]") : null;

    if (!bank || !sentenceBox || !hiddenInput) {
      return;
    }

    var tokens = Array.from(bank.querySelectorAll("[data-order-token]"));

    function createSentenceClone(sourceButton) {
      var clone = sourceButton.cloneNode(true);
      clone.type = "button";
      clone.disabled = false;
      clone.classList.remove("btn-secondary");
      clone.classList.add("btn-outline-secondary");
      clone.dataset.cloneForTokenIndex = sourceButton.dataset.tokenIndex;
      return clone;
    }

    function refreshAnswerInput() {
      hiddenInput.value = Array.from(
        sentenceBox.querySelectorAll("[data-order-token]"),
      )
        .map(function (button) {
          return button.dataset.cloneForTokenIndex || button.dataset.tokenIndex;
        })
        .join(",");
    }

    tokens.forEach(function (button) {
      button.addEventListener("click", function () {
        if (button.disabled) {
          return;
        }
        var clone = createSentenceClone(button);
        clone.addEventListener("click", function (event) {
          event.stopPropagation();
          clone.remove();
          button.disabled = false;
          button.classList.remove("is-used");
          button.setAttribute("aria-disabled", "false");
          refreshAnswerInput();
        });
        sentenceBox.appendChild(clone);
        button.disabled = true;
        button.classList.add("is-used");
        button.setAttribute("aria-disabled", "true");
        refreshAnswerInput();
      });

      button.addEventListener("keydown", function (event) {
        if (event.key === "Enter") {
          event.preventDefault();
          button.click();
        }
      });
    });

    sentenceBox.addEventListener("click", function (event) {
      var button = event.target.closest("[data-order-token]");
      if (!button || button.disabled) {
        return;
      }
      var sourceTokenIndex =
        button.dataset.cloneForTokenIndex || button.dataset.tokenIndex;
      var sourceButton = bank.querySelector(
        '[data-token-index="' + sourceTokenIndex + '"]',
      );
      if (sourceButton) {
        sourceButton.disabled = false;
        sourceButton.classList.remove("is-used");
        sourceButton.setAttribute("aria-disabled", "false");
      }
      button.remove();
      refreshAnswerInput();
    });

    form.addEventListener("submit", function () {
      refreshAnswerInput();
    });

    refreshAnswerInput();
  });
});

document.addEventListener("DOMContentLoaded", function () {
  var feedback = document.getElementById("quiz-feedback");
  if (feedback) {
    var focusTarget = feedback.querySelector(
      "button, [href], input, select, textarea",
    );
    try {
      (focusTarget || feedback).focus({ preventScroll: true });
    } catch (e) {
      (focusTarget || feedback).focus();
    }
  }
});
