// Small pieces the Bayesian page's hand-drawn charts share: a linear scale,
// an SVG path through points, and a value read off a curve between two of
// its grid points. Drawing only: every value drawn comes from the API.

/** A linear map from [domainLow, domainHigh] to [rangeLow, rangeHigh]. */
export function linear(
  domainLow: number,
  domainHigh: number,
  rangeLow: number,
  rangeHigh: number,
): (value: number) => number {
  const span = domainHigh - domainLow || 1;
  return (value) => rangeLow + ((value - domainLow) / span) * (rangeHigh - rangeLow);
}

/** "M x,y L x,y …" through the points, in order. */
export function pathThrough(points: [number, number][]): string {
  return points
    .map(([x, y], index) => `${index === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`)
    .join(" ");
}

/** The curve's height at `at`, straight between the grid points around it; 0 outside the grid. */
export function heightAt(xs: number[], ys: number[], at: number): number {
  for (let index = 1; index < xs.length; index += 1) {
    const left = xs[index - 1] ?? 0;
    const right = xs[index] ?? 0;
    if (at >= left && at <= right) {
      const share = right === left ? 0 : (at - left) / (right - left);
      return (ys[index - 1] ?? 0) + share * ((ys[index] ?? 0) - (ys[index - 1] ?? 0));
    }
  }
  return 0;
}
