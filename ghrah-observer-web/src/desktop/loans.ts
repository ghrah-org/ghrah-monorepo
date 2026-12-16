import { h, shallowReactive, watch } from "vue";
import type { ObserverOffer } from "../host-contract.ts";
import { t } from "./locale.ts";
import type { useSession } from "./session.ts";
import type { Content, DesktopWindow, Loan } from "./topology.ts";

/** 只保留本次借出时的接收者。内容在途换页或卸载后，新输入框不能接收旧选区。 */
export function useLoans(session: Pick<ReturnType<typeof useSession>, "snapshot" | "send" | "writable">) {
  const offers = shallowReactive(new Map<string, ObserverOffer>());
  const accepted = new Map<string, ObserverOffer>();
  let requested: { surface: string; window: string; offer: ObserverOffer } | undefined;

  function offer(id: string, value: ObserverOffer) {
    offers.set(id, value);
    return () => {
      if (offers.get(id) === value) offers.delete(id);
    };
  }

  watch(session.snapshot, snapshot => {
    const live = new Set<string>();
    for (const win of snapshot?.windows ?? []) {
      const loan = win.guest;
      if (!loan) continue;
      live.add(loan.binding);
      if (requested?.surface === loan.surface && requested.window === win.id
        && snapshot?.receipt?.error === null && offers.get(loan.surface) === requested.offer) {
        accepted.set(loan.binding, requested.offer);
      }
    }
    for (const binding of accepted.keys()) if (!live.has(binding)) accepted.delete(binding);
    if (snapshot?.receipt) requested = undefined;
  }, { flush: "sync" });

  function recipient(loan: Loan) {
    const target = offers.get(loan.surface);
    return accepted.get(loan.binding) === target ? target : undefined;
  }

  function quote(loan: Loan, editorId: string, current: () => string | undefined) {
    const target = recipient(loan);
    if (!target) return undefined;
    return (text: string) => {
      if (!session.writable.value || current() !== editorId || !text.trim() || recipient(loan) !== target) return false;
      const host = session.snapshot.value?.windows.find(win => win.id === loan.destination.parent);
      return host?.guest?.binding === loan.binding && host.guest.surface === loan.surface && target.appendQuote(text);
    };
  }

  function lend(tab: Content, win: DesktopWindow, value: ObserverOffer) {
    if (!session.writable.value || offers.get(tab.id) !== value || tab.source?.slot !== "tabs") return;
    requested = { surface: tab.id, window: win.id, offer: value };
    session.send({ action: "lend", target: tab.id, source: tab.source,
      destination: { parent: win.id, slot: "guest" }, expectedOccupant: null });
  }

  function toolbar(win: DesktopWindow) {
    const loan = win.guest;
    const disabled = !session.writable.value;
    if (loan) {
      return h("button", {
        "aria-label": t.return, disabled,
        onClick: () => session.send({ action: "return", target: loan.surface, binding: loan.binding }),
      }, t.return + " · " + (recipient(loan)?.title ?? t.guest));
    }
    const snapshot = session.snapshot.value;
    const options = snapshot?.apps.flatMap(app => !snapshot.lenders.includes(app.entry) ? [] :
      app.contents.flatMap(tab => {
        const value = offers.get(tab.id);
        return value && tab.source?.slot === "tabs" ? [{ tab, value }] : [];
      })) ?? [];
    return h("select", {
      "aria-label": t.lend, title: options.length ? t.lend : t.noOffers,
      value: "", disabled: disabled || !options.length,
      onChange(event: Event) {
        const control = event.target as HTMLSelectElement;
        const option = options.find(o => o.tab.id === control.value);
        control.value = "";
        if (option) lend(option.tab, win, option.value);
      },
    }, [
      h("option", { value: "", disabled: true }, options.length ? t.lend : t.noOffers),
      ...options.map(({ tab, value }) => h("option", { key: tab.id, value: tab.id },
        value.title + " · " + t.tab + " " + tab.number)),
    ]);
  }
  return { offer, recipient, quote, lend, toolbar };
}
