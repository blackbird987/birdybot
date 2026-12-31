import type { BotSettings } from "../../contract";
import { BotVersion } from "../components/bot-restart";
import { Brake } from "../components/brake";
import { Content, TitledPage } from "../components/page";
import { Empty, Panel, Section } from "../components/panel";
import { LeadsOn } from "../components/part";
import { QuietHours } from "../components/quiet-hours";
import { Nudges, Schedules } from "../components/schedules";
import { UsageAccount } from "../components/usage";
import { useChanging } from "../lib/changing";
import { useBotSettings, useData } from "../lib/data";
import { accountsHref, devicesHref } from "../lib/router";

function UsagePart({ now: { usage, usage_note } }: { now: BotSettings }) {
  const now = useData().now();
  return (
    <Section title="Usage" side={null}>
      {usage.length === 0 ? (
        <Empty>There are no figures yet</Empty>
      ) : (
        <Panel className="divided bg-card">
          {usage.map((account) => (
            <UsageAccount key={account.label} usage={account} now={now} />
          ))}
          {usage_note !== null && <p className="p-4 text-[0.9375rem] text-medium">{usage_note}</p>}
        </Panel>
      )}
    </Section>
  );
}

function Parts({ now, take }: { now: BotSettings; take: (now: BotSettings) => void }) {
  const changing = useChanging(take);
  return (
    <>
      <UsagePart now={now} />
      <Section title="Pings and quiet hours" side={null}>
        <Panel className="divided bg-card">
          <ul>
            <QuietHours quiet={now.quiet} changing={changing} />
          </ul>
          <LeadsOn href={devicesHref()} title="Pings on this device" line="Whether you get them here, and what about." />
        </Panel>
      </Section>
      <Section title="By itself" side={null}>
        <Schedules now={now} changing={changing} />
        <Nudges nudges={now.nudges} />
        {now.brake && (
          <Panel className="divided bg-card">
            <ul>
              <Brake brake={now.brake} changing={changing} />
            </ul>
          </Panel>
        )}
      </Section>
      <Section title="The bot" side={null}>
        <Panel className="divided bg-card">
          <ul>
            <BotVersion bot={now.bot} changing={changing} />
          </ul>
          <LeadsOn href={devicesHref()} title="Devices and apps" line="Phones and PCs that are let in." />
          <LeadsOn href={accountsHref()} title="Claude accounts" line="Whether each one works, and signing in again." />
        </Panel>
      </Section>
    </>
  );
}

/** What is set for the whole bot, a summary per part. What there is more of has a page of its own. */
export function BotSettingsScreen() {
  const [loaded, take] = useBotSettings();
  return (
    <TitledPage title="Settings" ready={loaded.state === "ready"}>
      <Content loaded={loaded}>{(now) => <Parts now={now} take={take} />}</Content>
    </TitledPage>
  );
}
