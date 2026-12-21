// Chainlit's header_links only supports active links. T4 will supply the report.
function renderHeader() {
  const logo = document.querySelector("#welcome-screen img.logo");
  if (logo && logo.alt !== "Knit") logo.alt = "Knit";
  const toolbar = document.querySelector("#readme-button")?.parentElement;
  if (!toolbar || document.querySelector("#knit-report")) return;
  const report = document.createElement("button");
  report.id = "knit-report";
  report.textContent = "Отчёт";
  report.disabled = true;
  report.title = "появится после первого обновления";
  report.style.cssText = "font-size:.875rem;opacity:.65;cursor:help;padding:.5rem";
  toolbar.prepend(report);
}
const style = document.createElement("style");
// Hide only the empty list banner. Keep load errors and empty search results.
style.textContent = `
  #delete-thread,
  #thread-history > .alert[role="status"].bg-blue-50 { display: none }
`;
document.head.append(style);
// Recheck toolbar IDs and empty-state markup when upgrading Chainlit 2.12.
// Skip text chunks streamed into existing message nodes.
new MutationObserver(records => {
  if (records.some(r => Array.from(r.addedNodes).some(n => n.nodeType === 1))) renderHeader();
}).observe(document.body, { childList: true, subtree: true });
renderHeader();
