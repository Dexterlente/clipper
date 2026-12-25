# Video Clipper

A Linux Tkinter app for saving clips or entire videos as MP4 or MP3.

## Setup

The app needs Python 3 with Tkinter, FFmpeg (including `ffprobe`), and a recent `yt-dlp` on your PATH. These commands install them on Debian and Ubuntu.

```bash
sudo apt install python3-tk ffmpeg pipx
pipx ensurepath
pipx install 'yt-dlp[default]'
```

Open a new terminal after updating your PATH. For YouTube, install Deno on your PATH as described in the [yt-dlp JavaScript setup guide](https://github.com/yt-dlp/yt-dlp/wiki/EJS#deno).

Run the app from its directory.

```bash
python3 clipper.py
```

Paste a single video URL and choose MP4 or MP3. Use **Check Info** to see the title and duration before downloading. If the source omits the duration, the app displays **Unavailable**.

- For a clip, select **Clip**, enter Start and End as `HH:MM:SS` or `MM:SS`, and click **Download Clip**.
- For multiple clips from the same video, enter each range and click **Add Clip**. Select any unwanted ranges and click **Remove**. When the queue is ready, click **Download N Clips** to save each queued range as a separate file in the selected format. Failed ranges stay in the queue for another attempt.
- For the whole recording, select **Entire video** and click **Download Full Video**. The filename uses the title.

The activity log shows progress and the full saved path. By default, files go into `Downloads/clipper/youtube/YYYY-MM-DD`. Use **Browse** to choose where the `clipper` folder goes or to select an existing `clipper` or `clipper/youtube` folder. The date defaults to your local date when you start the download. Use **Choose Date…** to select a specific date for the folder, or **Use Today** in the calendar to return to the default. The selected date applies to the whole queue. If a filename is already taken, the next download gets a numeric suffix such as `(2)`.

The app warns if an MP4 has no audio track. If a range produces an empty clip, check the timestamps and try again.

```text
~/Downloads/clipper/youtube/2026-12-24/Video Title [00-01-15_to_00-01-45].mp4
~/Downloads/clipper/youtube/2026-12-24/Video Title.mp4
```
# clipper
