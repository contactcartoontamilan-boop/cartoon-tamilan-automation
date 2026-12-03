# V14 hourly CartoonTamilan publishing

Every IST hour the Oracle worker prepares one chapter as an Instagram feed post
and a Facebook Page post. Each scheduled slot retains its verified queue, images
and file hashes under `output/v14/image_posts/batches/`. Older schedule entries
and delivery journals continue to be read.

At 09:00, 12:00 and 18:00 IST the worker releases episodes from ongoing series
as Instagram Reels, Facebook Reels, YouTube Shorts and full landscape YouTube
readings. It prepares the next slot ahead of time. An eligible overdue episode
can use the next release slot, with one episode per format in each slot.
Selection starts at episode 1, rotates across available series and requires
the next consecutive chapter. While an earlier upload for a series awaits confirmation, newly chosen releases come from other ready series. Each platform receives a series in episode order.
An uncertain delivery pauses later episodes of that series on that platform.
A Facebook upload awaiting processing is checked by its existing video ID.

The local video renderer uses FFmpeg, the existing Tamil voice configuration
and the chapter text from the website. Reels close with spoken Tamil directions
and a two-destination end card. When YouTube confirms the full reading, its
real watch URL is added to the same episode’s short-form captions. Existing opt-in Instagram Stories and
X feed posts use their corresponding enabled channels.

## Oracle configuration

Deploy this branch to the isolated V14 checkout and set private values in the
Oracle .env. Never put credentials in GitHub or chat.

Base image publishing:

- CT_V14_AUTO_SCHEDULE_QUEUE=true
- CT_V14_LIVE_PUBLISH=YES_I_APPROVE_V14
- DRY_RUN=false
- CT_V14_ENABLE_INSTAGRAM=true
- CT_V14_ENABLE_FACEBOOK=true
- META_PAGE_ID and META_PAGE_ACCESS_TOKEN
- INSTAGRAM_USER_ID
- PUBLIC_MEDIA_DIR and PUBLIC_MEDIA_BASE_URL; the public URL must serve generated
  JPG and MP4 files over HTTPS.

Optional X image posts require CT_V14_ENABLE_X=true and X_API_KEY, X_API_SECRET,
X_ACCESS_TOKEN and X_ACCESS_TOKEN_SECRET.

The Oracle deployment runs `ct_v14_oracle_setup.py` to configure the local-media
and requested channel flags in the existing private `.env`, and to install the
minute cron entry for this checkout. Subsequent deployments respect operator
edits. YouTube requires YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET and
YOUTUBE_REFRESH_TOKEN with the upload scope.

## Anime news and analytics

The hourly worker refreshes the RSS collector and analytics report. Configure
curated feeds in data/anime_news_sources.json. A source entry looks like:

```json
{"name":"Official studio news","url":"https://official.example/rss","official_source_confirmed":true,"allowed_hosts":["official.example"]}
```

Only add domains you have verified as official. Headlines are written to
output/v12/news_review_queue.json for fact and rights review; news is not
auto-published. Add a genuine analytics export at data/analytics_daily.csv
with date,pageviews,source,story_url columns. The worker writes
output/growth_report.json; without the CSV it reports analytics_csv_missing.
This is CSV analytics integration, not a live analytics API connection.

## Worker

Run the scheduler once per minute from Oracle cron:

```cron
* * * * * cd /home/ubuntu/cartoon-tamilan-v14-social-test && set -a && . ./.env && set +a && .venv/bin/python ct_v14_scheduler.py --poll-seconds 0 >> logs/v14_scheduler.log 2>&1
```

The worker schedules at most one fresh story per hourly slot. It records image
and video delivery attempts in SQLite. Meta or YouTube results that cannot be
confirmed are marked for reconciliation and are never blindly retried. A GitHub
Actions deployment does not itself create or publish a post.

From the Oracle checkout, run `.venv/bin/python ct_v14_scheduler.py --status` to
see module receipt counts, recent results, the next IST slots and preparation errors.
