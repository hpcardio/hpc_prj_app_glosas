(() => {
  "use strict";
  const normalize = value => String(value).normalize("NFD").replace(/[̀-ͯ]/g, "").toLocaleLowerCase();
  // Multi-select pickers of the payables filters (suppliers and account
  // classification). Defaults keep the supplier picker as it was; the
  // data-* attributes on the root configure the others.
  function initializePickers() {
  document.querySelectorAll("[data-supplier-picker]").forEach(root => {
    if (root.dataset.pickerReady) return;
    root.dataset.pickerReady = 'true';
    const config = {
      optionsId: root.dataset.optionsId || "supplier-picker-options",
      selectedId: root.dataset.selectedId || "supplier-picker-selected",
      separator: root.dataset.separator || ",",
      noun: root.dataset.noun || "fornecedor(es)",
      allLabel: root.dataset.allLabel || "Todos os fornecedores.",
      emptyLabel: root.dataset.emptyLabel || "Nenhum fornecedor encontrado. Ajuste a pesquisa.",
      showCode: root.dataset.showCode !== "false",
      listAll: root.dataset.listAll === "true",
    };
    const options = JSON.parse(document.getElementById(config.optionsId).textContent);
    const initial = JSON.parse(document.getElementById(config.selectedId).textContent);
    const selected = new Map(initial.map(item => [String(item.codigo), item]));
    const search = root.querySelector(".supplier-picker-search");
    const chips = root.querySelector("[data-supplier-chips]");
    const ids = root.querySelector("[data-supplier-ids]");
    const query = root.querySelector("[data-supplier-query]");
    const results = root.querySelector("[data-supplier-results]");
    const status = root.querySelector("[data-supplier-status]");
    let open = false;
    function syncHidden() {
      ids.value = [...selected.keys()].join(config.separator);
      if (query) query.value = selected.size ? "" : search.value.trim();
    }
    function renderChips() {
      chips.replaceChildren();
      selected.forEach((item, id) => {
        const chip = document.createElement("span");
        chip.className = "supplier-picker-chip";
        const name = document.createElement("span");
        name.textContent = item.nome;
        const remove = document.createElement("button");
        remove.type = "button";
        remove.textContent = "×";
        remove.setAttribute("aria-label", "Remover " + item.nome);
        remove.addEventListener("click", () => {
          selected.delete(id);
          renderChips();
          renderResults();
          search.focus();
        });
        chip.append(name, remove);
        chips.append(chip);
      });
      syncHidden();
    }
    function renderResults() {
      const term = normalize(search.value.trim());
      const showAll = config.listAll && open && !term;
      results.replaceChildren();
      results.hidden = !term && !showAll;
      status.classList.toggle("supplier-picker-assistive", !term);
      if (!term && !showAll) {
        status.textContent = selected.size ? `${selected.size} ${config.noun} selecionado(s).` : config.allLabel;
        return;
      }
      const matches = term
        ? options.filter(item => normalize(item.nome).includes(term) || (config.showCode && String(item.codigo).includes(term)))
        : options;
      const limit = config.listAll ? matches.length : 20;
      status.textContent = matches.length
        ? `${matches.length} encontrado(s). Mostrando ${Math.min(limit, matches.length)}. ${selected.size} selecionado(s).`
        : config.emptyLabel;
      matches.slice(0, limit).forEach(item => {
        const id = String(item.codigo);
        const label = document.createElement("label");
        label.className = "supplier-picker-option";
        const check = document.createElement("input");
        check.type = "checkbox";
        check.checked = selected.has(id);
        const text = document.createElement("span");
        text.textContent = config.showCode
          ? item.nome + (item.sem_cadastro ? " · Sem cadastro no MV" : " · " + id)
          : item.nome;
        check.addEventListener("change", () => {
          if (check.checked) selected.set(id, item); else selected.delete(id);
          renderChips();
          status.textContent = `${selected.size} ${config.noun} selecionado(s).`;
        });
        label.append(check, text);
        results.append(label);
      });
    }
    search.addEventListener("input", () => { renderResults(); if (query) query.value = selected.size ? "" : search.value.trim(); });
    search.addEventListener("keydown", event => {
      if (event.key === "Escape") { search.value = ""; open = false; renderResults(); }
    });
    if (config.listAll) {
      search.addEventListener("focus", () => { open = true; renderResults(); });
      document.addEventListener("click", event => {
        if (open && root.isConnected && !event.composedPath().includes(root)) { open = false; renderResults(); }
      });
    }
    root.closest("form").addEventListener("submit", syncHidden);
    renderChips();
    renderResults();
  });
  }
  initializePickers();
  document.addEventListener('htmx:afterSwap', initializePickers);
})();
