// WOW V17 PropsMadness Autonomous Intelligence (V3.0.5) — Service Worker
// Governance: can_execute=false | Read-only research | V17_TERMINAL_REDUCER preserved

chrome.runtime.onInstalled.addListener(() => {
  chrome.sidePanel
    .setPanelBehavior({ openPanelOnActionClick: true })
    .catch((err) => console.error("sidePanel.setPanelBehavior failed:", err));
});

chrome.action.onClicked.addListener(async (tab) => {
  if (tab && tab.windowId !== undefined) {
    try {
      await chrome.sidePanel.open({ windowId: tab.windowId });
    } catch (err) {
      console.error("sidePanel.open failed:", err);
    }
  }
});
