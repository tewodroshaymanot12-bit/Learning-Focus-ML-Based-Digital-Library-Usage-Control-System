const API_URL = "http://127.0.0.1:8765/v1/classify";
const RULES_API_URL = "http://127.0.0.1:8765/v1/dashboard/rules";
const TOKEN_API_URL = "http://127.0.0.1:8765/v1/extension/token";
const BLOCK_RULE_ID_BASE = 10000;
const MAX_BLOCKED_DOMAINS = 1000;

const classifyButton = document.querySelector("#classify");
const blockButton = document.querySelector("#block-site");
const currentSite = document.querySelector("#current-site");
const blockedSites = document.querySelector("#blocked-sites");
const suggestions = document.querySelector("#suggestions");
const status = document.querySelector("#status");

let activeTab;
let currentDomain;

function getDomain(tabUrl) {
  try {
    const url = new URL(tabUrl);
    if (url.protocol !== "http:" && url.protocol !== "https:") {
      return null;
    }
    return url.hostname.toLowerCase().replace(/\.$/, "");
  } catch {
    return null;
  }
}

function domainIsValid(domain) {
  return typeof domain === "string" && getDomain(`https://${domain}`) === domain;
}

async function getBridgeToken() {
  const response = await fetch(TOKEN_API_URL, { cache: "no-store" });
  const result = await response.json();
  if (!response.ok) {
    throw new Error(result.error || `Local service returned HTTP ${response.status}.`);
  }
  if (typeof result.token !== "string" || result.token.length < 40) {
    throw new Error("The local service returned an invalid bridge token.");
  }
  return result.token;
}

async function getBlockedDomains() {
  const { blockedDomains = [] } = await chrome.storage.local.get("blockedDomains");
  if (!Array.isArray(blockedDomains) || blockedDomains.some((domain) => !domainIsValid(domain))) {
    throw new Error("Stored block rules are invalid. Remove the extension data and set them up again.");
  }
  return [...new Set(blockedDomains)].sort();
}

async function replaceManagedRules(domains) {
  if (domains.length > MAX_BLOCKED_DOMAINS) {
    throw new Error(`A maximum of ${MAX_BLOCKED_DOMAINS} blocked domains is supported.`);
  }
  const existingRules = await chrome.declarativeNetRequest.getDynamicRules();
  const removeRuleIds = existingRules
    .filter((rule) => rule.id >= BLOCK_RULE_ID_BASE && rule.id < BLOCK_RULE_ID_BASE + 2 * MAX_BLOCKED_DOMAINS)
    .map((rule) => rule.id);
  const addRules = domains.flatMap((domain, index) => [
    {
      id: BLOCK_RULE_ID_BASE + index,
      priority: 1,
      action: { type: "block" },
      condition: { urlFilter: `||${domain}/` }
    },
    {
      id: BLOCK_RULE_ID_BASE + MAX_BLOCKED_DOMAINS + index,
      priority: 1,
      action: { type: "block" },
      condition: { urlFilter: `||${domain}/`, resourceTypes: ["main_frame"] }
    }
  ]);
  await chrome.declarativeNetRequest.updateDynamicRules({ removeRuleIds, addRules });
}

async function synchronizeDashboardRules(domains) {
  try {
    const bridgeToken = await getBridgeToken();
    const response = await fetch(RULES_API_URL, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Learning-Focus-Token": bridgeToken
      },
      body: JSON.stringify({ domains })
    });
    const result = await response.json();
    if (!response.ok) {
      throw new Error(result.error || `Local service returned HTTP ${response.status}.`);
    }
    return { synchronized: true };
  } catch (error) {
    return { synchronized: false, error: error.message };
  }
}

async function saveDomains(domains) {
  const normalized = [...new Set(domains)].sort();
  if (normalized.some((domain) => !domainIsValid(domain))) {
    throw new Error("A block rule contains an invalid domain.");
  }
  const previous = await getBlockedDomains();
  await chrome.storage.local.set({ blockedDomains: normalized });
  try {
    await replaceManagedRules(normalized);
  } catch (error) {
    await chrome.storage.local.set({ blockedDomains: previous });
    throw error;
  }
  return synchronizeDashboardRules(normalized);
}

function setStatus(message) {
  status.textContent = message;
}

async function renderBlockedDomains() {
  const domains = await getBlockedDomains();
  blockedSites.replaceChildren();
  for (const domain of domains) {
    const item = document.createElement("li");
    const name = document.createElement("span");
    const removeButton = document.createElement("button");
    name.textContent = domain;
    removeButton.type = "button";
    removeButton.textContent = "Unblock";
    removeButton.addEventListener("click", async () => {
      try {
        const sync = await saveDomains(domains.filter((savedDomain) => savedDomain !== domain));
        await renderBlockedDomains();
        await updateCurrentSiteControl();
        setStatus(
          sync.synchronized
            ? `Unblocked ${domain}.`
            : `Unblocked ${domain}; dashboard sync unavailable. ${sync.error}`
        );
      } catch (error) {
        setStatus(error.message);
      }
    });
    item.append(name, removeButton);
    blockedSites.append(item);
  }
}

async function updateCurrentSiteControl() {
  const domains = await getBlockedDomains();
  if (!currentDomain) {
    currentSite.textContent = "Open a regular website to manage its domain rule.";
    blockButton.disabled = true;
    return;
  }
  const isBlocked = domains.includes(currentDomain);
  currentSite.textContent = `Current domain: ${currentDomain}`;
  blockButton.disabled = isBlocked || domains.length >= MAX_BLOCKED_DOMAINS;
  blockButton.textContent = isBlocked
    ? "This domain is blocked below"
    : "Block this domain and subdomains";
}

async function classifyCurrentPage() {
  if (!activeTab?.id || !currentDomain) {
    throw new Error("Classification is available only on a regular web page.");
  }
  const bridgeToken = await getBridgeToken();
  const [page] = await chrome.scripting.executeScript({
    target: { tabId: activeTab.id },
    func: () => ({
      title: document.title || "",
      description: document.querySelector('meta[name="description" i]')?.content || ""
    })
  });
  const response = await fetch(API_URL, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-Learning-Focus-Token": bridgeToken
    },
    body: JSON.stringify(page.result)
  });
  const result = await response.json();
  if (!response.ok) {
    throw new Error(result.error || `Local service returned HTTP ${response.status}.`);
  }
  suggestions.replaceChildren();
  if (result.suggestions.length === 0) {
    suggestions.textContent = "No labels met their tuned thresholds.";
    return;
  }
  const list = document.createElement("ul");
  for (const suggestion of result.suggestions) {
    const item = document.createElement("li");
    item.textContent = `${suggestion.label} — model score ${(suggestion.score * 100).toFixed(1)}%`;
    list.append(item);
  }
  suggestions.append(list);
  setStatus("Advisory only — no site was blocked.");
}

classifyButton.addEventListener("click", async () => {
  classifyButton.disabled = true;
  suggestions.textContent = "Classifying locally…";
  try {
    await classifyCurrentPage();
  } catch (error) {
    suggestions.textContent = "";
    setStatus(error.message);
  } finally {
    classifyButton.disabled = false;
  }
});

blockButton.addEventListener("click", async () => {
  if (!currentDomain) {
    return;
  }
  blockButton.disabled = true;
  try {
    const domains = await getBlockedDomains();
    const sync = await saveDomains([...domains, currentDomain]);
    await renderBlockedDomains();
    await updateCurrentSiteControl();
    setStatus(
      sync.synchronized
        ? `Blocked ${currentDomain} and its subdomains. Open blocked sites from this list to unblock.`
        : `Blocked ${currentDomain} and its subdomains; dashboard sync unavailable. ${sync.error}`
    );
  } catch (error) {
    setStatus(error.message);
    await updateCurrentSiteControl();
  }
});

async function initialize() {
  [activeTab] = await chrome.tabs.query({ active: true, currentWindow: true });
  currentDomain = getDomain(activeTab?.url || "");
  const domains = await getBlockedDomains();
  await replaceManagedRules(domains);
  const sync = await synchronizeDashboardRules(domains);
  await renderBlockedDomains();
  await updateCurrentSiteControl();
  if (!sync.synchronized) {
    setStatus(`Dashboard sync unavailable; local block rules remain active. ${sync.error}`);
  }
}

initialize().catch((error) => setStatus(error.message));
