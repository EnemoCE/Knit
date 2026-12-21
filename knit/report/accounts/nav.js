(() => {
  const account = document.createElement("a");
  account.href = "/account";
  account.textContent = "Аккаунт";
  account.style.cssText = "font-size:14px;padding:7px 8px";
  function attach() {
    const spending = document.getElementById("knit-spending");
    if (spending && !account.isConnected) spending.before(account);
    if (location.pathname === "/login") location.reload();
  }
  new MutationObserver(attach).observe(document.body, {subtree:true, childList:true});
  attach();
})();
