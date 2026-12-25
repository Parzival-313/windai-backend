# Demand response in AEOLUS

## What it does

AEOLUS forecasts Bangladesh's national electricity demand for the next day, hour by hour. It then plans which flexible
use can move to a better hour: irrigation pumps, electric three-wheeler charging, cooling of large buildings, and factories,
water pumps and cold stores. It is advice only. AEOLUS does not control any equipment.

## Forecast and its accuracy

The forecast uses seven days of demand from the public log of Power Grid Bangladesh PLC, the weather forecast, the date and
Eid. It was trained on data up to December 2025 and tested on 340 days of 2026 that it had never seen. The average error was
3.7 percent. Guessing the same as yesterday gave 6.2 percent. The band shown around the forecast held 70 percent of hours.

## Simulated result

With 1,050 MW of flexible use enabled, the plan lowered the daily peak by 463 MW on average and avoided 518 GWh of 3,666 GWh
of power cuts, or 14 percent. The peak became worse on 5 of 340 days. The fixed rule "avoid 5 pm to 11 pm" lowered it by 48 MW
and made it worse on 143 days. These are simulations on real grid data, not results of a pilot.

## Cost and payback

Set-up is estimated at BDT 25.8 billion, from a US median of 200 dollars per kW. The value is about BDT 5.5 billion a year.
Payback is about 6.2 years, between 2.2 and 12.5. Payments to users are not included.

## Grid checks

This is a simulation. The government and its grid company decide; Aeolus AI switches nothing.

A plan is shown only when seven checks pass on the forecast: each group gets its full daily energy; no group gets extra power outside
its hours or above its limit; there is no higher peak; no hourly change is steeper than the grid already had; the load added in one
hour stays under 900 MW; if all new wind farms stop at once there is still no higher peak; and nothing is added in a closed hour.
On the real day the forecast can be wrong: on 5 of 340 days the highest hour would have been a little higher.

## The weak spot

Fewer power cuts are only true if oil plants can give a little more in the hours with cuts. With 1,000 MW of virtual wind the plan then
avoids 28 % of the cuts (wind alone 22 %). If oil plants cannot give more, it is 19 %, less than wind alone: moving use then
makes the cuts a little worse. The lower highest hour does not depend on this.
For that case there is a careful plan: it adds nothing in hours that had cuts the day before. It avoids 22 % of the cuts, as the wind
alone, and lowers the highest hour by 416 MW instead of 658 MW. Without spare oil power the normal plan gains nothing once a unit
that is cut off costs people more than BDT 46; the careful plan gains up to BDT 361. A study of November 2026 (RAPID) puts it at BDT 227.
At that price moving use is worth it only if oil plants have spare power; otherwise new power must come first.

## How much is AI

The AI makes the forecast. It matters on unusual days: on the 67 days for which it expected the biggest change it missed by 5.8 %,
"same as yesterday" by 9.7 %, the average of the last 7 days by 17.9 %. Over the whole year it adds little. On 340 days the daily plan with the AI forecast lowers the highest hour by 463 MW on average, one timetable a month made
without AI by 442 MW, and a simple fixed rule by 48 MW. Choosing the hours well is what counts.

The AI is also the guard against false data. If all data of a day are 15 % too high or too low, it notices 97 of 100 cases. "Same as
yesterday" notices 40 at most, the average of 7 days 17 at most, with about the same number of false alarms. For a normal day one
timetable a month is nearly as good: it brings 97 % of the value and needs no daily message, so a start with the timetable makes sense. A new plan each day adds little on top
and does not pay for itself. It is for days when oil plants have no spare power (then only the careful daily plan does hardly any harm), when an
hour must be closed, or when the AI expects something unusual.

## Forecasts sealed before the day

Each evening the forecast for the next day can be written into a file with a fingerprint that is never written again. The next day the
public grid log marks it. This tests the forecast. The effect of the plan stays a simulation, because nobody follows the plan.

## Nine zones

The Power Development Board publishes one evening value a day for nine zones. In 2026 the Mymensingh zone used 8.5 % of the evening power
and had 24.6 % of the power cuts. It lost 12.5 % of its evening use, Dhaka 2.2 %. If no zone could help another, 77 % of the planner's
evening effect would be left, or 84 % if users are signed up first where the cuts were worst. Single power lines are not known to us.

## One business

The planner also works for one company with its own meter file (slide 7, "One business"). It shows the usage, a forecast, a plan and
the saving, and says if it is not worth the price. The AI learned from 110 real meters and was tested on 45 others: it missed by
5.1 %, the best simple way (average of 7 days) by 5.9 %, and it was closest on 42 of 45. On an irregular steel factory a simple way is
better, so the planner tests five ways on the site's own past. If 10 % of the use from 5 pm to 11 pm moves, a middle company of about
300 kW would save about BDT 31,000 a month, 1 % of its bill. The meters are from Portugal and Korea, the prices from Bangladesh. The owner
decides; nothing is switched. No use is moved to 11 pm to 3 am, because the country is short of power then. The file is not stored.

## Who decides

Only a signed-in operator (an admin account) can approve or reject a plan, release strange data or stop all plans. Each decision goes
into a log that everybody can read without names and that the database refuses to change. A plan ends at midnight of its day.

## Limits

There is no pilot, customer or expert review yet. The sizes and usual hours of flexible loads are estimates. Local cable limits
are not known. Shifting use does not lower CO2 by itself, because coal often fills the night; wind and solar power do.
Farmers on the low-voltage tariff pay one flat price, so moving their use does not lower their bill today.
