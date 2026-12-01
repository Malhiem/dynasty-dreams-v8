import {test,expect} from '@playwright/test';
import {actors,dispose,league,type Actors} from '../support/access-history';
import {database,result,type League} from '../support/h2h';
import {ObjectId} from 'mongodb';

// Pick trades on the Trades screen: the team a trade is waiting on can accept,
// decline or edit it. Editing opens the trade maker on the team page with the
// trade's assets filled in; sending the edit puts the trade back with the other team.
let a: Actors, l: League, draftId: string;
test.beforeAll(async () => {
  a = await actors(); l = await league(a);
  const d = await result(await a.commissioner.api.post('/api/drafts', { data: {
    league_id: l.id, name: 'Edit draft', total_rounds: 3, time_per_pick: 60,
    draft_type: 'snake', snake_draft: true, pick_trading_enabled: true, trading_window_opens: 'immediately',
  } }));
  draftId = d.id || d._id; expect(draftId).toBeTruthy();
});
test.afterAll(async () => { if (a) await dispose(a); });

async function signedIn(browser: any, who: any) {
  const context = await browser.newContext();
  await context.addCookies((await who.api.storageState()).cookies.map((c: any) => ({ ...c, url: undefined, domain: c.domain || 'web', path: c.path || '/' })));
  await context.addInitScript((id: string) => { try { localStorage.setItem('activeLeagueId', id); localStorage.setItem('active_league_id', id); } catch {} }, l.id);
  return { context, page: await context.newPage() };
}
const trade = (id: string) => database(async db => db.collection('trades').findOne({ _id: new ObjectId(id) }));

test('T01 the awaited team edits a pick trade from the Trades screen and it goes back to the sender', async ({ browser }) => {
  const p = await result(await a.manager.api.post(`/api/drafts/${l.id}/propose-pick-trade`, { data: {
    proposer_team_id: l.teams[0].id, receiver_team_id: l.teams[1].id,
    proposer_assets: [{ type: 'pick', year: 2030, round: 1 }], receiver_assets: [],
  } }));
  const sender = await signedIn(browser, a.manager);
  await sender.page.goto('/transactions');
  await expect(sender.page.getByTestId(`pick-trade-${p.trade_id}`)).toBeVisible();
  await expect(sender.page.getByTestId(`pick-trade-accept-${p.trade_id}`), 'the sender cannot accept their own trade').toHaveCount(0);
  await sender.context.close();

  const receiver = await signedIn(browser, a.manager2);
  await receiver.page.goto('/transactions');
  await expect(receiver.page.getByTestId(`pick-trade-status-${p.trade_id}`)).toHaveText('Waiting on you');
  await expect(receiver.page.getByTestId(`pick-trade-decline-${p.trade_id}`)).toBeVisible();
  await receiver.page.getByTestId(`pick-trade-edit-${p.trade_id}`).click();

  // back on the team page, the trade maker already holds the current trade
  await expect(receiver.page).toHaveURL(/\/team\?team=/);
  await expect(receiver.page.getByTestId('tb-send-proposal')).toBeVisible();
  await expect(receiver.page.locator('[data-testid^="tb-pick-"]').first()).toBeVisible();
  // the sender picks how long the other team has to answer
  const picker = receiver.page.getByTestId('trade-deadline-select');
  await expect(picker.locator('option')).toHaveText(['30 minutes','1 hour','2 hours','4 hours','6 hours','12 hours','1 day','2 days','3 days','5 days','1 week','Indefinite']);
  await picker.selectOption('2h');
  await receiver.page.getByTestId('tb-send-proposal').click();

  await expect.poll(async () => (await trade(p.trade_id))!.awaiting_team_id).toBe(l.teams[0].id);
  const after = (await trade(p.trade_id))!;
  expect(after.status).toBe('pending_acceptance');
  expect(after.last_edited_by_team_id).toBe(l.teams[1].id);
  expect(after.revision).toBe(1);
  expect(after.response_deadline).toBe('2h');
  expect(after.response_expires_at).toBeTruthy();
  await receiver.context.close();

  // the sender now sees it waiting on them
  const back = await signedIn(browser, a.manager);
  await back.page.goto('/transactions');
  await expect(back.page.getByTestId(`pick-trade-status-${p.trade_id}`)).toHaveText('Waiting on you');
  await expect(back.page.getByTestId(`pick-trade-deadline-${p.trade_id}`)).toHaveText(/Expires in (1h 5\d|2h 0)m/);
  await back.page.getByTestId(`pick-trade-accept-${p.trade_id}`).click();
  await expect.poll(async () => (await trade(p.trade_id))!.status).toBe('pending_draft_review');
  await back.context.close();
});
