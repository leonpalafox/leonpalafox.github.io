// A small Gaussian process for daily closing prices, used by the home page demo.
//
// The process is Brownian motion on log prices, k(s, t) = σ² min(s, t): a random
// walk with no drift. Its posterior has a closed form. After the last known close
// the median stays at that price and the variance grows with the number of days;
// between two known closes it is a bridge that pinches shut at both ends.
// σ² is estimated once, so adding closes can only narrow the range.

export interface Observation {
  /** Trading-day index. */
  day: number;
  price: number;
}

export interface Settings {
  /** Variance of one trading day's log return. */
  variance: number;
}

export interface Fit extends Settings {
  /** Known closes, ordered by day. */
  observations: Observation[];
}

/** Estimates the daily variance from consecutive closes. */
export function fit(history: Observation[]): Settings {
  let sum = 0;
  for (let i = 1; i < history.length; i++) sum += Math.log(history[i].price / history[i - 1].price) ** 2;
  return { variance: sum / (history.length - 1) };
}

export function condition(observations: Observation[], settings: Settings): Fit {
  return { ...settings, observations: [...observations].sort((a, b) => a.day - b.day) };
}

/** Posterior mean and standard deviation of the log price. Days must not precede the first observation. */
export function predict(model: Fit, at: number[]): { mean: number[]; std: number[] } {
  const known = model.observations;
  const mean: number[] = [];
  const std: number[] = [];
  for (const day of at) {
    let i = known.length - 1;
    while (i > 0 && known[i].day > day) i--;
    const before = known[i];
    const after = known[i + 1];
    const elapsed = day - before.day;
    if (!after) {
      mean.push(Math.log(before.price));
      std.push(Math.sqrt(model.variance * elapsed));
    } else {
      const gap = after.day - before.day;
      const share = elapsed / gap;
      mean.push((1 - share) * Math.log(before.price) + share * Math.log(after.price));
      std.push(Math.sqrt((model.variance * elapsed * (gap - elapsed)) / gap));
    }
  }
  return { mean, std };
}

/** A standard normal that is fixed for each sample and day, so a path keeps its shape as closes are added. */
function noise(sample: number, day: number): number {
  let a = (Math.imul(sample + 1, 0x9e3779b1) ^ Math.imul(day + 1, 0x85ebca6b)) >>> 0;
  const uniform = () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
  return Math.sqrt(-2 * Math.log(1 - uniform())) * Math.cos(2 * Math.PI * uniform());
}

/**
 * Functions drawn from the posterior, as prices on every day from `from` to `to`.
 * Each is a random walk from the last known close, pinned at both ends when a later
 * close is known (a Brownian bridge). Days must not precede the first observation.
 */
export function samples(model: Fit, from: number, to: number, count: number): number[][] {
  const known = model.observations;
  const step = Math.sqrt(model.variance);
  const mean = predict(model, Array.from({ length: to - from + 1 }, (_, i) => from + i)).mean;
  return Array.from({ length: count }, (_, sample) => {
    const deviation = new Map<number, number>();
    for (let i = 0; i < known.length; i++) {
      const start = known[i].day;
      const end = known[i + 1]?.day ?? to;
      if (end < from) continue;
      const walk = [0];
      for (let day = start + 1; day <= end; day++) walk.push(walk[walk.length - 1] + step * noise(sample, day));
      const gap = end - start;
      walk.forEach((value, k) => {
        // Between two known closes, remove the drift that would miss the second one.
        deviation.set(start + k, known[i + 1] ? value - (k / gap) * walk[gap] : value);
      });
    }
    return mean.map((m, i) => Math.exp(m + (deviation.get(from + i) ?? 0)));
  });
}
