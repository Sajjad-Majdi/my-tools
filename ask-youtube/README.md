# ask-youtube

Quick setup prompt: "Use ask-youtube: open the Ask YouTube URL for my question in a signed-in browser tab, wait 10 s, run extract.js in the page, and read the video list."

Ask YouTube is YouTube's own AI that finds videos for a question. It is shown to signed-in accounts that have it
enabled. This tool is one URL plus one page script, so an agent gets the suggested videos in a single step.

## One-time login
1. The user signs in to YouTube in the browser the agent drives (any account with Ask YouTube).
2. The agent checks that the "Ask YouTube" button shows next to the search box.

## Use
1. Open `https://www.youtube.com/results?search_query=<URL-encoded question>&page=ai_search` in that tab.
   Write the question like you would to a person, with your limits: e.g. "Shortest video that makes alpha-beta
   pruning click. One video, English, 2-8 minutes, visual intuition, not a long lecture."
2. Wait about 10 seconds for the answer.
3. Run `extract.js` in the page (any "run JavaScript in page" tool; top-level `await` is used). It returns
   `id | duration | title channel views age` for each suggested video; the duration comes from each watch page.
4. If the answer is not what you need, ask a follow-up in the box at the bottom of the same page
   (or open a new question URL), then run `extract.js` again.

Notes: the answer shows only the videos (no transcript check). Very new videos with a handful of views may appear;
judge them before use.
