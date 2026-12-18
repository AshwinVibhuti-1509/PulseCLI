// Counts are bounded so all intermediate products stay exact in JS.
function check(a: number, t: number, n: number, p: number, ...extra: number[]) {
  if (
    ![a, t, n, p, ...extra].every(
      (x) => Number.isSafeInteger(x) && x >= 0 && x <= 1e12,
    ) ||
    a > t ||
    p < 1 ||
    p > 99
  )
    throw Error(
      "Use whole counts, attended ≤ completed and a target of 1–99%.",
    );
}
export function safety(a: number, t: number, target: number) {
  check(a, t, 0, target);
  const gap = target * t - 100 * a;
  return {
    target,
    no_data: !t,
    skips_available: t && gap <= 0 ? Math.floor(-gap / target) || 0 : null,
    consecutive_attends_needed:
      gap > 0 ? Math.ceil(gap / (100 - target)) : null,
  };
}
export function forecast(
  attended: number,
  completed: number,
  remaining: number,
  target: number,
) {
  check(attended, completed, remaining, target);
  const total = completed + remaining,
    need = Math.max(0, Math.ceil((target * total - 100 * attended) / 100));
  return {
    attended,
    completed,
    remaining,
    target,
    required_future_attended: total ? need : null,
    reachable: total ? need <= remaining : null,
    maximum_absence_buffer:
      total && need <= remaining ? remaining - need : null,
    maximum_possible_attended: attended + remaining,
    maximum_possible_total: total,
    no_data: !total,
  };
}
export function scenario(
  attended: number,
  completed: number,
  n: number,
  target: number,
  modeled_attended: number,
  modeled_skipped: number,
) {
  check(attended, completed, n, target, modeled_attended, modeled_skipped);
  const left = n - modeled_attended - modeled_skipped;
  if (left < 0) throw Error("Scenario exceeds remaining sessions.");
  const a = attended + modeled_attended,
    t = completed + modeled_attended + modeled_skipped;
  return {
    attended,
    completed,
    modeled_attended,
    modeled_skipped,
    target,
    projected_attended: a,
    projected_total: t,
    meets_target: t ? a * 100 >= t * target : null,
    partial: left > 0,
    unmodeled_remaining: left,
    no_data: !t,
  };
}
