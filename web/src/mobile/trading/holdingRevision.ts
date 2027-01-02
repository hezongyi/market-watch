import type { Spec } from "./trading";

// Mutate only the new draft. An unresolved entry still owns its entry policy.
export function retireFilledEntry(spec: Spec, aliases: ReadonlySet<string>) {
  const opening = spec.steps.filter(step => step.module === "entry" && step.intent.action === "open");
  if (opening.length && opening.every(step => aliases.has(step.id))) {
    const openingIds = new Set(opening.map(step => step.id));
    spec.steps = spec.steps.filter(step => !openingIds.has(step.id)).map(step =>
      step.after && openingIds.has(step.after) ? {...step, after: undefined} : step);
    delete spec.split_entry;
    delete spec.entry_policy;
    delete spec.entry_deadline;
    if (spec.template_source?.instances?.some(group => group.some(id => openingIds.has(id)))) delete spec.template_source;
  }
}
