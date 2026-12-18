import type { Page } from "@playwright/test";

export const selectors = {
  dropButton: (page: Page, playerId: string) => page.getByTestId(`roster-drop-btn-${playerId}`),
  dropConfirm: (page: Page, playerId: string) => page.getByTestId(`drop-confirm-${playerId}`),
  openSpotToast: (page: Page) => page.getByTestId("drop-add-player-toast"),
  dismissOpenSpotToast: (page: Page) => page.getByTestId("drop-toast-dismiss"),
  bullhorn: (page: Page, playerId: string) => page.getByTestId(`roster-megaphone-btn-${playerId}`),
  batchToast: (page: Page) => page.getByTestId("trade-block-batch-toast"),
  teamSwitcher: (page: Page) => page.getByTestId("team-switcher-select"),
  teamOption: (page: Page, teamId: string) => page.getByTestId(`team-option-${teamId}`),
  playerRow: (page: Page, playerId: string) => page.getByTestId(`player-row-${playerId}`),
};
