/* Poll quest generation jobs and update progress in place. */
(function () {
  var poll = document.querySelector("[data-job-poll]");
  if (!poll) {
    return;
  }
  var rows = Array.prototype.slice.call(
    poll.querySelectorAll("[data-job-id]")
  );
  if (!rows.length) {
    return;
  }
  var wasActive = rows.some(function (row) {
    return (
      row.getAttribute("data-job-state") === "queued" ||
      row.getAttribute("data-job-state") === "running"
    );
  });
  var reloaded = false;

  function setProgressBar(bar, value) {
    if (!bar) {
      return;
    }
    var percent = Math.round(Number(value) || 0);
    percent = Math.max(0, Math.min(100, percent));
    bar.setAttribute("aria-valuenow", String(percent));
    var filled = bar.querySelector(".filled");
    if (filled) {
      var classes = Array.prototype.slice.call(filled.classList);
      classes.forEach(function (className) {
        if (className.indexOf("progress-width-") === 0) {
          filled.classList.remove(className);
        }
      });
      filled.classList.add("progress-width-" + percent);
    }
    var hidden = bar.querySelector(".sr-only");
    if (hidden) {
      hidden.textContent = percent + "%";
    }
  }

  function apply(job) {
    rows.forEach(function (row) {
      if (row.getAttribute("data-job-id") !== String(job.id)) {
        return;
      }
      row.setAttribute("data-job-state", job.state);
      var state = row.querySelector(".job-state");
      if (state) {
        state.textContent = job.state;
      }
      var progress = row.querySelector(".job-progress");
      if (progress) {
        progress.textContent = job.progress + "%";
      }
      setProgressBar(row.querySelector(".progressbar"), job.progress);
      var message = row.querySelector(".job-message");
      if (message) {
        message.textContent = job.message || "";
      }
      var error = row.querySelector(".job-error");
      if (error) {
        error.textContent = job.error || "";
      }
    });
  }

  function tick() {
    var ids = rows
      .map(function (row) {
        return row.getAttribute("data-job-id");
      })
      .join(",");
    fetch("/admin/quests/jobs.json?ids=" + encodeURIComponent(ids), {
      headers: { Accept: "application/json" },
      credentials: "same-origin",
    })
      .then(function (response) {
        if (!response.ok) {
          return null;
        }
        return response.json();
      })
      .then(function (payload) {
        if (!payload || !payload.jobs) {
          return;
        }
        payload.jobs.forEach(apply);
        if (wasActive && !reloaded) {
          var stillActive = payload.jobs.some(function (job) {
            return job.state === "queued" || job.state === "running";
          });
          if (!stillActive) {
            reloaded = true;
            window.setTimeout(function () {
              window.location.reload();
            }, 700);
          }
        }
      })
      .catch(function () {
        /* A transient polling error is not worth interrupting the page. */
      });
  }

  window.setInterval(tick, 2000);
})();
