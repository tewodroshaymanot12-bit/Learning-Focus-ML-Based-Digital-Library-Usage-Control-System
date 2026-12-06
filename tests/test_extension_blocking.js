const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const popupScript = fs.readFileSync(
  path.join(__dirname, "..", "extension", "popup.js"),
  "utf8"
);

class FakeElement {
  constructor() {
    this.children = [];
    this.listeners = new Map();
    this.disabled = false;
    this.textContent = "";
    this.value = "";
  }

  addEventListener(type, listener) {
    this.listeners.set(type, listener);
  }

  append(...elements) {
    this.children.push(...elements);
  }

  replaceChildren(...elements) {
    this.children = [...elements];
    this.textContent = "";
  }
}

function createPopup({ blockedDomains = [], url = "https://example.test/page" } = {}) {
  const selectors = [
    "#classify",
    "#block-site",
    "#current-site",
    "#blocked-sites",
    "#suggestions",
    "#status"
  ];
  const elements = new Map(selectors.map((selector) => [selector, new FakeElement()]));
  const storage = { blockedDomains: [...blockedDomains] };
  const rules = [];
  const requests = [];
  const chrome = {
    storage: {
      local: {
        async get(key) {
          return { [key]: storage[key] };
        },
        async set(values) {
          Object.assign(storage, values);
        }
      }
    },
    tabs: {
      async query() {
        return [{ id: 1, url }];
      }
    },
    declarativeNetRequest: {
      async getDynamicRules() {
        return rules.map((rule) => JSON.parse(JSON.stringify(rule)));
      },
      async updateDynamicRules({ removeRuleIds, addRules }) {
        const removedIds = new Set(removeRuleIds);
        rules.splice(0, rules.length, ...rules.filter((rule) => !removedIds.has(rule.id)));
        rules.push(...JSON.parse(JSON.stringify(addRules)));
      }
    }
  };

  vm.runInNewContext(popupScript, {
    chrome,
    document: {
      querySelector: (selector) => elements.get(selector),
      createElement: () => new FakeElement()
    },
    fetch: async (url, options) => {
      requests.push({ url, options });
      return {
        ok: true,
        status: 200,
        async json() {
          return url.endsWith("/v1/extension/token")
            ? { token: "t".repeat(43) }
            : {};
        }
      };
    },
    URL
  });

  return { elements, requests, rules, storage };
}

test("block and unblock update the saved domain and dynamic DNR rule", async () => {
  const { elements, requests, rules, storage } = createPopup();
  await new Promise(setImmediate);

  await elements.get("#block-site").listeners.get("click")();

  assert.equal(storage.blockedDomains.join(","), "example.test");
  assert.equal(storage.bridgeToken, undefined);
  assert.ok(requests.some((request) =>
    request.url.endsWith("/v1/dashboard/rules") &&
    request.options.headers["X-Learning-Focus-Token"] === "t".repeat(43)
  ));
  assert.equal(rules.length, 2);
  assert.ok(rules.every((rule) => rule.action.type === "block"));
  const subresourceRule = rules.find((rule) => rule.id === 10000);
  const navigationRule = rules.find((rule) => rule.id === 11000);
  assert.equal(subresourceRule.condition.urlFilter, "||example.test/");
  assert.equal(subresourceRule.condition.resourceTypes, undefined);
  assert.equal(navigationRule.condition.urlFilter, "||example.test/");
  assert.deepEqual(navigationRule.condition.resourceTypes, ["main_frame"]);

  const unblockButton = elements.get("#blocked-sites").children[0].children[1];
  await unblockButton.listeners.get("click")();

  assert.equal(storage.blockedDomains.length, 0);
  assert.equal(rules.length, 0);
});

test("saved domains are restored as dynamic rules when the popup opens", async () => {
  const { rules } = createPopup({ blockedDomains: ["example.test"] });
  await new Promise(setImmediate);

  assert.equal(rules.length, 2);
  assert.ok(rules.every((rule) => rule.action.type === "block"));
  assert.equal(rules.find((rule) => rule.id === 10000).condition.resourceTypes, undefined);
  assert.deepEqual(rules.find((rule) => rule.id === 11000).condition.resourceTypes, ["main_frame"]);
});
