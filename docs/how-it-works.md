# Why Delvefall works this way

The decisions behind the site that the code cannot explain by itself. The code says what happens. This says why, and what breaks if it changes. The language model has its own account in [training/README.md](../training/README.md).

Numbers were measured between July and December 2026, on about 31,000 cards and 61,000 lines of rules text.

## Matching

**Lines, not whole cards.** Each line of rules text is one ability, so one matching ability is enough to find a card.

**Cleaning the text.**
- A card's own name becomes "this card", or names influence matching.
- Reminder text in brackets is dropped, except where the reminder is the rule. Without it, Cyclonic Rift reads as a plain bounce spell and loses the board wipe people buy it for.
- A mechanic joins that exception only if nearly all its cards print the reminder. Otherwise its cards split into two groups that no longer match.
- Flavour words before a dash are stripped using Scryfall's own lists, because some real keywords use the dash too.

**Common lines count for less.** Without a weight, every creature with flying matches every other at 100%. A line on five cards or fewer keeps full weight, because a line shared by two cards is a reprint in all but name, which is the best result there is.

**Lines are counted by shape, ignoring mana costs.** Overload appears with 22 different costs on 27 lines. Counted by exact text, each looked unique, and Vandalblast matched Dynacharge at 99% on that keyword alone.

**Percentages are calibrated.** Raw similarity sits in a narrow band that differs per model. A map turns it into the percentage shown, fitted to pairs judged by hand. The map belongs to the model: on the wrong one, a near identical line reads 62%.

**The cutoff is 70.** On rules text alone the quality boundary is 80, but the badge averages two scores and averages rarely reach 80.

**The badge is the number the cutoff and the order use.** Results always read in descending order of what is printed on them. So when a picked line has no tags, such as a bare "Vigilance, trample, haste", the tags are left out of the score. Counting them as zero would show 50% on a perfect match.

**Weaker matches open ten points at a time.** Opening them all at once makes "cheapest first" return the cheapest unrelated card in the game.

**Filters run inside the search, sorting after it.** A narrow search then looks deeper instead of trimming a finished list, and sorting never changes a percentage.

## Tags

**A blocklist, not a list of allowed tags.** Rare tags are the most useful, since sharing "wheel" says more than sharing "removal", and an allowed list would miss them. The weighting already quiets the very broad ones. Eight groups are blocked because they say nothing about what a card does: `card-names`, `cycle` (sets of related cards, not the cycling ability), `alliteration`, `flavors-of-vanilla`, `type-errata`, `unique-type-line`, `namesake-spell` and `intervening-if-clause`.

**Broader tags are inherited at half weight.** Tags form a tree. With no inheritance, two cards that both help creatures get past blockers can share nothing. At full weight, broad tags flood every pair, and the gap between a real match and a vague one falls from 0.199 to 0.078. Changing the half means refitting the tag percentages.

**Which line a tag belongs to is a guess.** Tagger tags whole cards. A line gets a tag when similar lines on other cards carry it far more often than cards in general do. The guess prefers missing a tag to adding a wrong one: putting a tag back is one click, while a wrong one pulls the whole search sideways. A tag that no line explains goes on no line.

**Tag matching has no index, on purpose.** So few cards pass the cutoff that an index never gets to stop early. It took 32 to 45ms, against 29ms for reading the whole small table.

## Unique cards

**A card is as unique as its most unusual line.** Flying plus one ability nobody else has still counts as unique.

**Scores are worked out from scratch whenever lines change.** A new card can make an old one less unique, and a deleted one can do the opposite. Updating only the changed cards would leave the rest wrong.

**The page shows a rank, not the score.** The most unique card scores 52%, which reads as a poor mark.

**Cards with no tags are left out.** Half their score is unknown, not low.

## Custom cards

**A list, never a verdict.** One wrong "this already exists" makes the site look broken. A list of close cards cannot be wrong in that way.

**Originality uses rules text alone.** Guessing the tag half from typed text was tested and agreed poorly with the real scores (a correlation of 0.43). A printed card typed in here can therefore read differently from its place on the unique page.

**Tag suggestions disappear when the model changes.** They are trained against one model. Against another they would still appear and mean nothing.

**The model runs as its own service.** It takes 1.25GB of memory, and each web worker would hold its own copy. On its own there is one copy, and it sleeps when nobody is typing. The page wakes it when the text box is first clicked.

## Decks and precons

**Precons are the yardstick.** A score of 0.24 means nothing alone. Precons are a fair comparison, being the same size and format and built to the same brief.

**Originality reads the most original half of a deck.** The rest is lands and staples that every deck shares. A fixed number of cards would favour some deck sizes, and a fraction mostly avoids that.

**Salt leaves out basic lands, and price keeps them.** How many basics a deck runs says nothing about how annoying it is, but they are part of what it costs.

**Play rate uses the middle card, not the average.** One very obscure card would drag an average to a place no card in the deck sits.

**New decks are marked as unsettled.** Salt comes from a yearly survey, so new cards have had no chance to collect votes. No votes is stored as unknown, never as zero.

**Swaps are stricter than search.** The site is proposing a card for a slot, not offering a list to browse.
- The bar is 75, not 70. That skips about a fifth of cards and says so.
- A replacement must share one of the card's rarest lines, or Stasis gets replaced by something that only shares its upkeep cost.
- It must cost about the same mana, because rules text cannot see the difference between a two mana rock and a six mana one.

**Decklists are matched by exact name.** In a search, a wrong guess is visible. In a list of a hundred cards it is not.

**An imported link is never opened directly.** The site takes the deck's id from it and builds its own address, so the link cannot point the server anywhere else. Imports are also capped across all visitors, because Archidekt sees every import as coming from one machine.

## Building the site

**The site is built from the top of the repository.** It shares code with the daily update through `common/`, such as the rules that clean a card's text, so both always read a card the same way. On Railway the service has no root directory and sets `RAILWAY_DOCKERFILE_PATH=web/Dockerfile`.

**The model service keeps its own copies.** It is built from `model_service/` alone, so `tools/check_sync.py` compares its prompt and library versions with the daily update's on every push.

## The daily update

**It runs at 11:00 UTC.** Scryfall publishes just after 10:00 and 22:00 UTC. The service's schedule lives in Railway's dashboard (`0 11 * * *`), with `RAILWAY_DOCKERFILE_PATH=ingest/Dockerfile`, built from the top of the repository and never restarted on failure.

**A card is embedded again only when its cleaned text changes.** The check is made on the cleaned text, so a change to the cleaning rules also updates exactly the cards it affects.

**Every card's row is offered every day.** Prices move and the game changer list is edited without the text changing. Rows with nothing new are skipped, which keeps "last changed" honest and the database small.

**Prices are the cheapest paper printing.** Digital cards, oversized promos and gold bordered cards are ignored, because they cannot go in a deck.

**Pounds are an estimate.** Scryfall gives dollars and euros only, so both are converted at the day's rate and averaged. Stored rates are used if the rate service is down.

**Only a 404 or 410 removes a decklist link.** Wizards' site answers 403 to most automated checks, so treating every failure as dead would have hidden 83 working links.

**A download that shrinks too much is refused.** Cards missing from Scryfall's file are removed, and tags and decks are replaced whole, so an empty or half-finished file would clear them from the site. A drop of more than a tenth fails the step, keeps the old data and is tried again the next night. The steps after it wait for that night too.

**Every run is written down.** `ingest/daily.py` keeps one row a run in `update_runs`, with the step it stopped at and the last line that step printed, which is its reason. The admin page shows the newest ten. A row that cannot be written never stops the update.

**An outside service notices a missing run.** A job that never starts cannot report itself. When `UPDATE_PING_URL` is set, each run ends by calling that address, with `/fail` added if it failed. The service emails when a call says so or does not come. The reason stays in the database.

**One update at a time.** A lock in the database keeps the daily update and any maintenance script apart. Times of day cannot do that, since a run can start late or by hand.

## The admin page

**One password, no accounts.** The site has one owner. The password is `ADMIN_KEY` on Railway, and with none set every admin address is a 404.

**The sign-in is a signed cookie.** Its key is made from the password, so changing the password signs out every browser, and nothing about a session is stored. The cookie lasts 30 days, goes only to `/admin`, and is not sent when another site submits a form here.

**Five wrong passwords lock an address out for 15 minutes.** The count is kept in memory by each web worker, so the real limit is up to ten, and a restart clears it. A long random password is what keeps the page safe. The limit only slows guessing.

## The database

**Vectors are stored at half precision.** Each then fits inside its row. It moved 3 of 7,935 search percentages by one point and left the top 100 unique cards in the same order. Any sum done outside the database has to restore the vectors to length 1 first.

**The search index is denser than the default** (`m=64`, `ef_construction=400`). Hundreds of identical lines link mostly to each other and trap the search. At `m=32`, 55 to 259 of 35,987 lines missed their best match. At 64, none did.

**Indexes are built after the table is filled, without parallel workers.** Filling a table with its index in place was slower and left lines missing their matches. Parallel workers need more shared memory than Railway's container has, and fail with an error that looks like a full disk.

**Each line is searched with its own query.** One combined query was 2.3 times slower.

**A new model is tried in a second column.** Replacing the vectors in place cannot be undone without running the old model again over everything. Setting `EMBED_COLUMN` switches the site to the trial, and unsetting it switches back.

**Library versions are pinned for the model.** A different version can shift new vectors slightly against the old ones, with no error. So on every pull request GitHub builds the daily update and the model service, and `tools/check_vectors.py` compares what they answer with vectors saved in `tests/`. After a new model is released, those have to be saved again.

## Outages and what they changed

**22 September 2026, first fault.** A library stopped installing numpy for the site, and every web worker failed on start. Railway sent visitors to the broken version because no health check path was set. numpy is now listed directly.

**22 September 2026, second fault.** A step of the daily update hung for 14 minutes with the database locked. The web app changes tables when it starts, so it waited behind that lock and served nothing. Three rules came from it:
- the web app gives up on a locked table after one second
- a change to a table first checks whether it is needed, because even a change that does nothing takes the lock
- update connections notice a dead link within minutes, and each step has a time limit

**Never hold a database connection while waiting for something else.** Four requests that each hold one and wait for another can block each other for good. Holding one while the model service wakes could repeat the September outage.

**22 September 2026, the model service.** It started a thread for each of the host's 48 processors while allowed only a few, and no request finished within 30 seconds. It is limited to 8.

**Pound prices.** The rate service refuses requests with no proper name attached, and the stored rates hid the failure because they were close to right.

## Privacy and visitors

**No address is stored.** A visitor's address is mixed with a secret that changes daily and is then deleted, so past days cannot be traced to anyone, by the site's owner included.

**Counting happens on the server.** Nothing is stored on the visitor's device to count them, which is what would call for a consent banner.

**Decks stay in the browser.** Deck pages have no address of their own, so a list never ends up in a link or a server log. Custom card text is sent the same way for the same reason.

**The last forwarded address is the real one.** Railway adds it, and anything before it can be made up by the visitor. Putting a proxy such as Cloudflare's in front would change which entry to read.

## Search engines

**The card sitemap is split by how much cards are played.** Google reports coverage per file, so a split shows where indexing stops.

**A page's "last changed" date is the day its text changed.** If every page carries the same date, Google stops trusting any of them. A card never seen to change gives no date.

**Each precon ranking is its own page, and its era filter is not.** "Cheapest precons" answers a different question from "saltiest precons". An era only narrows the same list.

## Reports from visitors

**Reports become tests for the next model.** If a filter is hiding a missing card, the visitor is told and nothing is stored, because the model did nothing wrong.

**Tag reports do not ask which way the mistake runs.** The site knows whether the tag was on the line, and records it at the time, because tags are worked out again later.

**Reports keep card names as well as ids, with the model and percentages of the day.** Cards can leave the database and scores change with the model, and an old report still has to make sense.
