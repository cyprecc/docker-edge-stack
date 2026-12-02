(() => {
  "use strict";
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");

  const toast = (message) => {
    document.querySelectorAll(".toast").forEach((el) => el.remove());
    const el = document.createElement("div");
    el.className = "toast";
    el.setAttribute("role", "status");
    el.textContent = message;
    document.body.append(el);
    setTimeout(() => {
      el.classList.add("leaving");
      el.addEventListener("animationend", () => el.remove(), { once: true });
    }, 1900);
  };

  document.addEventListener("click", async (event) => {
    const button = event.target.closest("[data-copy]");
    if (!button) return;
    const field = document.getElementById(button.dataset.copy);
    try {
      await navigator.clipboard.writeText(field.value);
      toast("已复制到剪贴板");
    } catch {
      field.focus();
      field.select();
      field.setSelectionRange(0, field.value.length);
      toast("已选中链接，请使用系统复制菜单");
    }
  });

  document.addEventListener("focusin", (event) => {
    if (event.target instanceof HTMLTextAreaElement && event.target.readOnly) event.target.select();
  });

  for (const checkbox of document.querySelectorAll("[data-show-passwords]")) {
    const update = () => checkbox.form.querySelectorAll("[data-password]").forEach((field) => {
      field.type = checkbox.checked ? "text" : "password";
    });
    checkbox.addEventListener("change", update);
    update();
  }

  for (const root of document.querySelectorAll("[data-wizard]")) {
    const select = root.querySelector("select[name=protocol]");
    const port = root.querySelector("input[name=port]");
    const name = root.querySelector("input[name=name]");
    const details = root.querySelector("[data-template-details]");
    const path = root.querySelector("input[name=path]");
    const update = (fill) => {
      const choice = select.selectedOptions[0];
      details.textContent = choice.dataset.details;
      path.disabled = !choice.hasAttribute("data-path");
      if (!fill) return;
      if (!port.dataset.manual) port.value = choice.dataset.port;
      if (!name.dataset.manual) name.value = choice.textContent;
      if (!reduced.matches && details.animate) details.animate(
        [{ opacity: .35, transform: "translateY(4px)" }, { opacity: 1, transform: "translateY(0)" }],
        { duration: 220, easing: "ease-out" });
    };
    for (const field of [port, name]) field.addEventListener("input", () => {
      if (field.value) field.dataset.manual = "1"; else delete field.dataset.manual;
    });
    select.addEventListener("change", () => update(true));
    update(false);
  }

  document.addEventListener("submit", (event) => {
    if (event.defaultPrevented) return;
    const button = event.submitter || event.target.querySelector("button[type=submit], button:not([type])");
    if (!button) return;
    if (button.classList.contains("is-busy")) { event.preventDefault(); return; }
    button.classList.add("is-busy");
    button.setAttribute("aria-busy", "true");
  });

  // Mobile and desktop browsers may restore the submitted page from bfcache.
  addEventListener("pageshow", () => {
    document.querySelectorAll("button.is-busy").forEach((button) => {
      button.classList.remove("is-busy");
      button.removeAttribute("aria-busy");
    });
  });

  for (const el of document.querySelectorAll("[data-count]")) {
    const target = Number(el.dataset.count);
    if (!target || reduced.matches) continue;
    const started = performance.now();
    const duration = 650;
    const step = (now) => {
      const progress = Math.min((now - started) / duration, 1);
      el.textContent = String(Math.round(target * (1 - Math.pow(1 - progress, 3))));
      if (progress < 1) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }
})();
