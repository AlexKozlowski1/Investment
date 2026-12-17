# Market Journal

Every weekday evening, GitHub runs `fetch_market.py` for free and adds a row to `data/market_journal.csv` with the day's market data and top headlines. Open the CSV in Excel, or import it into the Market Journal dashboard for charts and pattern analysis.

**What each row contains:** S&P 500, Nasdaq, Dow, VIX, 10-year Treasury yield, WTI oil, gold and bitcoin (level plus daily change); all 11 S&P 500 sector moves; prices for every ticker in `watchlist.txt`; and up to 8 headlines, each tagged with a topic (Fed & rates, AI & tech, Energy…) and a tone (positive, neutral or negative for stocks).

---

## Setup (about 15 minutes, one time)

### 1. Create a GitHub account and a private repository

1. Sign up at github.com if you don't have an account.
2. Click **+** (top right) → **New repository**.
3. Name it `market-journal`, choose **Private**, and click **Create repository**.

Private is recommended because it's your personal research log. A free account includes 2,000 minutes a month of automated runs for private repos; this job uses roughly 1–2 minutes per day.

### 2. Upload the files

On the new repo's page, click **uploading an existing file**, then drag in everything from this folder **including the `.github` folder**:

```
market-journal/
├── .github/workflows/daily-market-journal.yml
├── data/.gitkeep
├── .github/workflows/weekly-graham.yml
├── fetch_market.py
├── graham.py
├── graham_inputs.csv
├── requirements.txt
├── watchlist.txt
└── README.md
```

Click **Commit changes**.

> **If the `.github` folder doesn't upload** (some browsers hide folders starting with a dot): click **Add file → Create new file**, type `.github/workflows/daily-market-journal.yml` as the name (the slashes create the folders), paste in the file's contents, and commit.

### 3. Let the job save its results

Go to **Settings → Actions → General → Workflow permissions**, select **Read and write permissions**, and click **Save**.

### 4. Run it the first time, with a year of history

1. Open the **Actions** tab. If asked, click the button to enable workflows.
2. Click **Daily market journal** in the left sidebar.
3. Click **Run workflow**, enter `365` for the backfill box, and click the green **Run workflow** button.
4. After 1–2 minutes it shows a green check. Open `data/market_journal.csv` in your repo and you'll see a year of daily prices. (Headlines can't be backfilled, so news starts today.)

From then on it runs by itself every weekday at 5:30 pm New York time.

Then do the same for **Weekly Graham value check** (no inputs needed) to get your first valuation right away. After that it runs every Saturday.

### 5. (Optional) Better summaries and tagging with Claude

Without this, headlines are tagged with simple keyword rules and the summary is a plain description of the day's moves. With it, Claude reads the headlines and numbers and writes a short beginner-friendly summary, plus more accurate topic and tone tags.

1. Create an API key at console.anthropic.com (this is separate from a Claude.ai subscription and is billed per use; one short request a day typically costs very little).
2. In your repo: **Settings → Secrets and variables → Actions → New repository secret**.
3. Name it `ANTHROPIC_API_KEY`, paste the key, and click **Add secret**.

To use a different Claude model, add a repository **variable** (same page, **Variables** tab) named `ANTHROPIC_MODEL` with the model name.

---

## Using the data

**In the Market Journal dashboard:** On GitHub, open `data/market_journal.csv`, click the download button (⤓, "Download raw file"), then in the dashboard go to **Data & settings → Import CSV**. Importing again later is safe: days are matched by date and updated, not duplicated.

**In Excel:** Download the file the same way and open it, or use **Data → From Text/CSV**. Handy starting points: a line chart of `sp500` over time, or a pivot table of average `sp500_chg` by topic.

**Changing your watchlist:** Edit `watchlist.txt` on GitHub (pencil icon), one ticker per line, and commit. Both the daily job and the Graham check pick it up on their next run.

**Graham results in the dashboard:** Download `data/graham_valuation.csv` and import it the same way; the dashboard recognizes it and fills in the Graham value tab.

---

## Your shareable website (GitHub Pages)

`index.html` is a public web page that reads the CSV files straight from this repo, so it updates itself after every run. No downloading or importing needed.

**Turn it on (one time):**
1. Go to **Settings → Pages**.
2. Under **Build and deployment**, set **Source** to **Deploy from a branch**.
3. Set the branch to **main** and the folder to **/ (root)**, then select **Save**.
4. Wait 1–2 minutes and refresh the page. GitHub shows your site's address at the top, like `https://yourname.github.io/your-repo/`.

Share that link with anyone. After each daily or weekly run, the site picks up the new data within a few minutes.

**Good to know:** GitHub Pages is free for public repos. If you make the repo private, the site needs a paid GitHub plan. The website doesn't include the dashboard's "Ask about patterns" tab, because that needs a private API key, which can't safely go on a public page.

---

## The Graham value check

`graham.py` runs weekly and applies Benjamin Graham's methods from *The Intelligent Investor* and *Security Analysis* to every stock in your watchlist. Results land in `data/graham_valuation.csv` (latest) and `data/graham_history.csv` (every week, so you can watch how value and price drift apart over time).

### The two valuation formulas

**Graham's intrinsic value formula** (his 1974 revision):

```
Value = EPS × (8.5 + 2g) × 4.4 / Y
```

EPS is the last 12 months of earnings per share. **g** is expected yearly earnings growth over the next 7–10 years, in percent. 8.5 is the P/E Graham considered fair for a company with no growth. 4.4 was the yield on top-rated (AAA) corporate bonds when he published it, and **Y** is today's AAA yield, pulled from the Federal Reserve's FRED database. Higher bond yields mean lower stock values, because bonds become a better alternative.

**The Graham Number:**

```
Graham Number = √(22.5 × EPS × book value per share)
```

This is the most Graham thought a cautious investor should pay: a P/E of 15 times a price-to-book of 1.5 equals 22.5. It ignores growth entirely, which makes it much stricter.

**Margin of safety** for each is `(value − price) / value`. Positive means the stock trades below its estimated value; Graham wanted a meaningful cushion (often a third or more) before buying, because estimates can be wrong.

### The seven tests for a defensive investor

| Column | Test | How it's checked here |
|---|---|---|
| `c_size` | Adequate size | Annual revenue of at least $2 billion (Graham's $100M in 1971, adjusted for inflation) |
| `c_financial` | Strong finances | Current ratio of at least 2, and long-term debt no larger than working capital. Skipped (n/a) for banks, utilities and real estate, as Graham did |
| `c_stability` | Earnings stability | Positive earnings in each of the past 10 years |
| `c_dividends` | Dividend record | Dividends paid every year for the last 20 |
| `c_growth` | Earnings growth | Average earnings of the last 3 years at least one-third higher than the first 3 years of the decade (Graham's exact method) |
| `c_pe` | Moderate P/E | Price no more than 15 times average earnings of the past 3 years |
| `c_pb` | Moderate price-to-book | Price-to-book of 1.5 or less, or P/E × P/B of 22.5 or less |

Each shows `pass`, `fail`, `n/a` or `unknown` (data missing). `criteria_passed` / `criteria_tested` gives the score.

### 10 years of earnings from the SEC (recommended)

Graham's stability and growth tests use 10 years of earnings, but Yahoo only provides about 4. The SEC's EDGAR database has every U.S. public company's official annual reports (10-K filings) for free, usually going back to 2009 or 2010. The script uses it automatically once you add a contact email, which the SEC asks every automated tool to include:

1. Go to **Settings → Secrets and variables → Actions → New repository secret**.
2. Name it `SEC_CONTACT_EMAIL` and enter your email address. It's only sent to the SEC with each request; it isn't shown publicly or added to your data.
3. Select **Add secret**, then run **Weekly Graham value check** from the Actions tab.

The script adjusts older earnings for later stock splits (for example, a company that split 10-for-1 reports pre-split earnings per share in its older filings), and uses the newest filing for each year, since later reports include corrections. Results show where each company's history came from in the `eps_source` column, and the full yearly history in `eps_history`.

**What can still be short:** companies that went public recently, and foreign companies that file different reports with the SEC, fall back to Yahoo's 4 years. The `notes` column flags any stock with fewer than 10 years.

### Your own growth estimates

The growth rate drives the formula, and it's the least certain input. The script uses analysts' 5-year estimate when Yahoo has one, then last year's earnings growth, then 5%. It caps growth at 15%, because the formula produces unrealistic values for very fast growers (Graham warned about this himself).

To use your own estimate, add a line to `graham_inputs.csv`:

```
ticker,growth_pct
NVDA,12
XOM,3
```

### Reading the results sensibly

Graham designed these tests in an era of factories, railroads and utilities. Most of today's large tech companies fail several of them (high P/E, high price-to-book, short dividend histories) even when they're excellent businesses, because much of their value comes from software, brands and networks that don't show up as book value. A failing score means "this isn't a Graham-style bargain," not "this is a bad company." Where the model is most useful is in comparing similar, mature companies and in forcing you to ask what growth rate a stock's price already assumes.

### In Excel

Open `graham_valuation.csv`. To try your own numbers, add a column with this formula (EPS in F, growth in H, AAA yield in J):

```
=F2*(8.5+2*H2)*4.4/J2
```

and for the Graham Number (book value per share in G):

```
=IF(AND(F2>0,G2>0),SQRT(22.5*F2*G2),"")
```

To set the AAA yield yourself instead of using FRED, add a repository variable named `GRAHAM_AAA_YIELD` (for example `5.8`).

---

## When something goes wrong

**GitHub emails you when a run fails.** Open the failed run in the Actions tab and expand the red step to see the message.

**"Could not download prices"**: Price data comes from Yahoo Finance through the free `yfinance` library, which is unofficial and occasionally rate-limited or broken by Yahoo changes. Usually it works again the next day. Click **Re-run jobs** to try again now. If it keeps failing for several days, updating the library usually fixes it (`yfinance` releases fixes often; the requirements file already picks up the newest version on each run).

**"Permission denied" when saving**: Step 3 wasn't saved. Recheck the workflow permissions setting.

**A headline feed stopped working**: The script uses several free news feeds, so one failing doesn't stop the run. To swap one out, edit the `FEEDS` list near the top of `fetch_market.py`.

**Missing days:** Market holidays have no row, by design. If GitHub skipped a run, start one manually from the Actions tab with a small backfill like `5` to fill the gap in prices.

---

## Good to know

- Prices are daily closes, not live quotes, and are for research, not trading decisions. Check anything you plan to act on against your brokerage.
- Headline tone is an automated guess. Treat "news mood" patterns as hints worth investigating, not proof that news caused a move.
- If you ever make the repo public, GitHub pauses scheduled runs after 60 days without activity in it. You can switch them back on from the Actions tab.
