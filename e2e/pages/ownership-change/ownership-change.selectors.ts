import type { Page } from "@playwright/test";

export const selectors = {
  cog: (page: Page) => page.getByTestId("app-preferences-cog"),
  windowOption: (page: Page, value: string) => page.getByTestId(`ownership-window-${value}`),
  activeWindow: (page: Page, value: string) => page.getByTestId(`ownership-window-active-${value}`),
  change: (page: Page, playerId: string) => page.getByTestId(`ownership-change-${playerId}`),
  anyChange: (page: Page) => page.locator("[data-testid^='ownership-change-']"),
  tradeBlockOwnership: (page: Page, playerId: string) => page.getByTestId(`trade-block-ownership-${playerId}`),
  rosterCell: (page: Page, playerId: string) => page.getByTestId(`roster-own-cell-${playerId}`),
  playerRow: (page: Page, playerId: string) => page.getByTestId(`player-row-${playerId}`),
  playerCardOwnership: (page: Page) => page.getByTestId("player-card-ownership"),
  tradeButton: (page: Page, playerId: string) => page.getByTestId(`roster-trade-btn-${playerId}`),
  tradeAsset: (page: Page, playerId: string) => page.getByTestId(`tb-asset-${playerId}`),
  poolHeader: (page: Page, text: string) => page.getByTestId("players-sort-pct_change").filter({ hasText: text }),
};
