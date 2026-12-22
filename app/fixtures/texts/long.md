**Short answer: keep the harmonic method, and add a wind correction only for the three northern stations.** The rest of the coast is already inside the margin you asked for, and a correction there makes some days worse.

## What I compared

A year of measured water levels, from 1 January to 30 November, against three ways of predicting them:

- **Harmonic, as it is now.** 37 constituents per station, refitted once a year.
- **Harmonic plus wind.** The same, plus a term for wind speed and direction over the past 6 hours.
- **Nearest neighbour.** Look up the 20 most similar days in the past ten years and average them.

I left out storm surges above 80 cm. There were four, and no method that only looks at tide and local wind gets those right.

## The numbers

Average error in centimetres over the whole period. Lower is better.

| Station | Harmonic | With wind | Neighbour | Days over 15 cm |
| --- | ---: | ---: | ---: | ---: |
| Westkade | 6.1 | 5.9 | 8.4 | 9 |
| Oude Sluis | 5.8 | 6.0 | 7.9 | 7 |
| Molenhaven | 6.4 | 6.3 | 9.1 | 11 |
| Noorderpier | 11.7 | 7.2 | 10.8 | 41 |
| Zandplaat | 12.9 | 7.8 | 11.5 | 48 |
| Vuurtoren | 10.4 | 7.1 | 10.2 | 33 |

The first three hardly move. The last three nearly halve. That fits the map: those stations sit at the end of a shallow channel, and a north wind pushes water into it that has nowhere to go.

## Why not simply everywhere

It is tempting to switch the wind term on for all six and be done. Three reasons not to:

1. **It costs accuracy where there is none to win.** Oude Sluis gets slightly worse, because the wind sensor there stands behind a row of trees and reads low from the south-west.
2. **It adds a dependency.** The wind feed was down for 19 hours in March. With the term on, those hours fall back to a guess.
3. **It is harder to explain.** A harbour master can check a harmonic table by hand. A table that changes with the forecast needs a sentence of explanation on every page.

> The margin that was agreed is 15 cm on 9 out of 10 days. The southern stations make that on 97 out of 100 days without any change.

## How it would work

For the northern stations the chart gets a second, thinner line: the tide without wind stays, the line with wind is drawn over it. When the wind feed is older than two hours the second line goes away and the page says so.

```ts
function levels(station: Station, at: Date): Levels {
  const tide = harmonic(station, at);
  if (!station.windTerm) return { tide };
  const wind = latestWind(station);
  // Better no line than a line drawn from old wind.
  if (wind === null || ageMinutes(wind, at) > 120) return { tide, stale: true };
  return { tide, withWind: tide + station.windTerm(wind) };
}
```

### Fitting it

- One fit per station, on the odd days of the year, checked on the even days.
- The wind term has 4 numbers. More than that starts to learn the weather of this one year.
- Refit every January, together with the harmonic constituents.

### What changes for people

- The three southern pages stay exactly as they are.
- The three northern pages get the extra line and one sentence that explains it.
- The booklet for next year keeps the plain table, with a note that wind can add 30 cm in the north.

## What I am not sure about

The measured levels at Zandplaat jump by 4 cm on 9 June and stay there. That looks like a sensor that was moved, not like water. I fitted the two parts separately, which makes Zandplaat look about 0.6 cm better than it would with one fit. Somebody who knows the site should say whether the sensor was serviced that week.

I also could not test an east wind above 6 on the scale. There were only two such days all year.

## What I would do next

1. Add the wind term for Noorderpier, Zandplaat and Vuurtoren.
2. Show both lines for a month next to each other, without announcing it.
3. Look at the days over 15 cm again after that month, and only then change the text on the page.
