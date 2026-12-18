import CategoryStandingsCard from "./CategoryStandingsCard";
import StandingsTiebreakersCard from "./StandingsTiebreakersCard";
import TrophyTogglesCard from "./TrophyTogglesCard";
import { SeasonAwardsTab } from "./SeasonAwardsTab";

/** League Structure sections for how the season is decided and rewarded. */
export default function LeagueStructureAwardsSections() {
  return (
    <>
      <CategoryStandingsCard />
      <StandingsTiebreakersCard />
      <StandingsTiebreakersCard playoff />
      <TrophyTogglesCard />
      <SeasonAwardsTab />
    </>
  );
}
