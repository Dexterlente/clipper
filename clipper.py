#!/usr/bin/env python3
import calendar
from datetime import date
from itertools import count, zip_longest
import json
import math
import os
from pathlib import Path
from queue import Empty, Queue
import re
import shutil
import signal
import subprocess
from tempfile import TemporaryDirectory
from threading import Lock, Thread
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from urllib.parse import urlsplit


SAVED_PREFIX = "Saved file: "
OUTPUT_SUBFOLDER = Path("clipper", "youtube")


def downloads_folder():
    if shutil.which("xdg-user-dir"):
        try:
            folder = Path(subprocess.check_output(
                ["xdg-user-dir", "DOWNLOAD"], text=True, stderr=subprocess.DEVNULL,
            ).rstrip("\n"))
            if folder.is_absolute() and folder != Path.home():
                return folder
        except (OSError, subprocess.CalledProcessError):
            pass
    return Path.home() / "Downloads"


def parse_timestamp(value):
    match = re.fullmatch(r"(?:([0-9]{1,6}):)?([0-5][0-9]):([0-5][0-9])", value.strip())
    if not match:
        raise ValueError("Enter both timestamps as HH:MM:SS or MM:SS.")
    hours, minutes, seconds = (int(part or "0") for part in match.groups())
    return hours * 3600 + minutes * 60 + seconds


def format_timestamp(seconds, separator=":"):
    hours, remainder = divmod(int(seconds), 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}{separator}{minutes:02d}{separator}{seconds:02d}"


def format_range(clip_range):
    start, end = clip_range
    return f"{format_timestamp(start)} to {format_timestamp(end)}"


def make_download_args(url, clip_range, audio_only):
    name = "%(title).150B"
    args = [
        "--no-overwrites", "--newline", "--progress", "--no-quiet", "--no-simulate",
        "--print", f"after_move:{SAVED_PREFIX}%(filepath)j",
    ]
    if clip_range is not None:
        start, end = clip_range
        section = f"*{format_timestamp(start)}-{format_timestamp(end)}"
        timestamps = f"{format_timestamp(start, '-')}_to_{format_timestamp(end, '-')}"
        args += ["--download-sections", section]
        name += f" [{timestamps}]"
    args += ["--output", f"{name}.%(ext)s"]
    if audio_only:
        args += ["--format", "ba/b", "--extract-audio", "--audio-format", "mp3"]
    else:
        args += [
            "--format", "bv[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv+ba/b",
            "--merge-output-format", "mp4", "--recode-video", "mp4",
        ]
        if clip_range is not None:
            args.append("--force-keyframes-at-cuts")
    return [*args, "--", url]


class Clipper:
    def __init__(self, root):
        self.root = root
        self.events = Queue()
        self.process_lock = Lock()
        self.process = None
        self.closing = False
        self.busy = False
        self.video_info = None
        self.clip_queue = []
        self.downloads_folder = downloads_folder()
        self.selected_date = None

        self.url = tk.StringVar()
        self.entire_video = tk.BooleanVar()
        self.start = tk.StringVar(value="00:00:00")
        self.end = tk.StringVar()
        self.queue_rows = tk.Variable(value=())
        self.folder = tk.StringVar(value=str(self.downloads_folder))
        self.save_date_label = tk.StringVar(value="Today")
        self.audio_only = tk.BooleanVar()
        self.video_title = tk.StringVar(value="—")
        self.duration = tk.StringVar(value="—")
        self.status = tk.StringVar(value="Ready")

        root.title("Video Clipper")
        root.minsize(580, 400)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(0, weight=1)
        frame = ttk.Frame(root, padding=16)
        frame.grid(sticky="nsew")
        frame.columnconfigure(1, weight=1)
        frame.rowconfigure(11, weight=1)

        ttk.Label(frame, text="Video URL").grid(row=0, column=0, sticky="w", padx=(0, 12))
        url_entry = ttk.Entry(frame, textvariable=self.url, width=52)
        url_entry.grid(row=0, column=1, sticky="ew")
        self.check_button = ttk.Button(frame, text="Check Info", command=self.check_info)
        self.check_button.grid(row=0, column=2, padx=(8, 0), sticky="ew")
        ttk.Label(frame, text="Title").grid(row=1, column=0, sticky="nw", pady=(8, 0))
        title = ttk.Label(frame, textvariable=self.video_title, wraplength=440)
        title.grid(row=1, column=1, columnspan=2, sticky="ew", pady=(8, 0))
        title.bind("<Configure>", lambda event: title.configure(wraplength=event.width))
        ttk.Label(frame, text="Duration").grid(row=2, column=0, sticky="w")
        ttk.Label(frame, textvariable=self.duration).grid(row=2, column=1, sticky="w")

        ttk.Label(frame, text="Download").grid(row=3, column=0, sticky="w", pady=(12, 0))
        scope = ttk.Frame(frame)
        scope.grid(row=3, column=1, columnspan=2, sticky="w", pady=(12, 0))
        ttk.Radiobutton(scope, text="Clip", variable=self.entire_video, value=False).pack(side="left")
        ttk.Radiobutton(scope, text="Entire video", variable=self.entire_video, value=True).pack(
            side="left", padx=(12, 0)
        )

        ttk.Label(frame, text="Clip range").grid(row=4, column=0, sticky="w", pady=(5, 0))
        times = ttk.Frame(frame)
        times.grid(row=4, column=1, columnspan=2, sticky="w", pady=(5, 0))
        ttk.Label(times, text="Start").pack(side="left", padx=(0, 6))
        self.start_entry = ttk.Entry(times, textvariable=self.start, width=11)
        self.start_entry.pack(side="left")
        ttk.Label(times, text="End").pack(side="left", padx=(12, 6))
        self.end_entry = ttk.Entry(times, textvariable=self.end, width=11)
        self.end_entry.pack(side="left")
        self.add_button = ttk.Button(times, text="Add Clip", command=self.add_clip)
        self.add_button.pack(side="left", padx=(12, 0))

        ttk.Label(frame, text="Queued clips").grid(row=5, column=0, sticky="nw", pady=(8, 0))
        queue_frame = ttk.Frame(frame)
        queue_frame.grid(row=5, column=1, sticky="ew", pady=(8, 0))
        self.queue_list = tk.Listbox(
            queue_frame, listvariable=self.queue_rows, height=3, width=25,
            selectmode="extended", exportselection=False,
        )
        queue_scrollbar = ttk.Scrollbar(queue_frame, orient="vertical", command=self.queue_list.yview)
        self.queue_list.configure(yscrollcommand=queue_scrollbar.set)
        queue_scrollbar.pack(side="right", fill="y")
        self.queue_list.pack(side="left", fill="both", expand=True)
        self.remove_button = ttk.Button(frame, text="Remove", command=self.remove_clips)
        self.remove_button.grid(row=5, column=2, padx=(8, 0), pady=(8, 0), sticky="new")
        self.queue_list.bind("<<ListboxSelect>>", self.update_scope)

        ttk.Label(frame, text="Save under").grid(row=6, column=0, sticky="w", pady=(8, 0))
        ttk.Entry(frame, textvariable=self.folder).grid(row=6, column=1, sticky="ew", pady=(8, 0))
        ttk.Button(frame, text="Browse…", command=self.choose_folder).grid(
            row=6, column=2, padx=(8, 0), pady=(8, 0), sticky="ew"
        )
        ttk.Label(frame, text="Save date").grid(row=7, column=0, sticky="w", pady=(8, 0))
        ttk.Label(frame, textvariable=self.save_date_label).grid(row=7, column=1, sticky="w", pady=(8, 0))
        ttk.Button(frame, text="Choose Date…", command=self.choose_date).grid(
            row=7, column=2, padx=(8, 0), pady=(8, 0), sticky="ew"
        )
        ttk.Label(frame, text="Format").grid(row=8, column=0, sticky="w", pady=(8, 0))
        formats = ttk.Frame(frame)
        formats.grid(row=8, column=1, columnspan=2, sticky="w", pady=(8, 0))
        ttk.Radiobutton(formats, text="Video + audio (MP4)", variable=self.audio_only, value=False).pack(side="left")
        ttk.Radiobutton(formats, text="Audio only (MP3)", variable=self.audio_only, value=True).pack(side="left", padx=(12, 0))

        self.download_button = ttk.Button(frame, text="Download Clip", command=self.download_media)
        self.download_button.grid(row=9, column=0, columnspan=3, pady=(12, 0), sticky="w")
        ttk.Label(frame, textvariable=self.status).grid(
            row=10, column=0, columnspan=2, sticky="w", pady=(10, 4)
        )
        self.progress = ttk.Progressbar(frame, mode="indeterminate", length=110)
        self.progress.grid(row=10, column=2, sticky="e", pady=(10, 4))
        activity = ttk.Frame(frame)
        activity.grid(row=11, column=0, columnspan=3, sticky="nsew")
        self.log = tk.Text(activity, state="disabled", height=12, width=60, wrap="word", padx=6, pady=4)
        scrollbar = ttk.Scrollbar(activity, orient="vertical", command=self.log.yview)
        scrollbar.pack(side="right", fill="y")
        self.log.pack(side="left", fill="both", expand=True)
        self.log.configure(yscrollcommand=scrollbar.set)

        self.url.trace_add("write", self.clear_info)
        self.entire_video.trace_add("write", self.update_scope)
        self.update_scope()
        url_entry.focus_set()
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(75, self.poll_events)

    def clear_info(self, *_):
        self.video_info = None
        self.video_title.set("—")
        self.duration.set("—")

    def update_scope(self, *_):
        entire_video = self.entire_video.get()
        can_edit_queue = not entire_video and not self.busy
        clip_state = "!disabled" if can_edit_queue else "disabled"
        for widget in (self.start_entry, self.end_entry, self.add_button):
            widget.state([clip_state])
        self.queue_list.configure(state="normal" if can_edit_queue else "disabled")
        self.remove_button.state(["!disabled" if can_edit_queue and self.queue_list.curselection() else "disabled"])
        if entire_video:
            text = "Download Full Video"
        elif self.clip_queue:
            queued_count = len(self.clip_queue)
            text = f"Download {queued_count} Clips" if queued_count > 1 else "Download Queued Clip"
        else:
            text = "Download Clip"
        self.download_button.configure(text=text)

    def entered_clip_range(self):
        start = parse_timestamp(self.start.get())
        end = parse_timestamp(self.end.get())
        if end <= start:
            raise ValueError("End must be later than Start.")
        return start, end

    def refresh_queue(self):
        self.queue_rows.set(tuple(format_range(clip_range) for clip_range in self.clip_queue))
        self.queue_list.selection_clear(0, "end")
        self.update_scope()

    def add_clip(self):
        try:
            clip_range = self.entered_clip_range()
            if clip_range in self.clip_queue:
                raise ValueError("That range is already queued.")
        except ValueError as error:
            messagebox.showerror("Add Clip", str(error), parent=self.root)
            return
        self.clip_queue.append(clip_range)
        self.refresh_queue()
        self.queue_list.see("end")
        self.end.set("")
        self.start_entry.focus_set()

    def remove_clips(self):
        for index in reversed(self.queue_list.curselection()):
            del self.clip_queue[index]
        self.refresh_queue()

    def choose_folder(self):
        folder = filedialog.askdirectory(parent=self.root, initialdir=self.folder.get(), mustexist=True)
        if folder:
            self.folder.set(folder)

    def choose_date(self):
        today = date.today()
        month = (self.selected_date or today).replace(day=1)
        dialog = tk.Toplevel(self.root)
        dialog.title("Choose save date")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        frame = ttk.Frame(dialog, padding=10)
        frame.grid()

        def select(value):
            self.selected_date = value
            self.save_date_label.set(value.isoformat() if value else "Today")
            dialog.destroy()

        def move_month(offset):
            nonlocal month
            year, index = divmod(month.year * 12 + month.month - 1 + offset, 12)
            month = date(year, index + 1, 1)
            render_month()

        previous = ttk.Button(frame, text="‹", width=3, command=lambda: move_month(-1))
        previous.grid(row=0, column=0)
        heading = ttk.Label(frame, anchor="center")
        heading.grid(row=0, column=1, columnspan=5, sticky="ew")
        following = ttk.Button(frame, text="›", width=3, command=lambda: move_month(1))
        following.grid(row=0, column=6)
        for column, name in enumerate(calendar.day_abbr):
            ttk.Label(frame, text=name, anchor="center").grid(row=1, column=column, sticky="ew")

        day_buttons = []
        for row in range(2, 8):
            for column in range(7):
                button = ttk.Button(frame, width=4)
                button.grid(row=row, column=column)
                day_buttons.append(button)

        def render_month():
            heading.configure(text=month.strftime("%B %Y"))
            previous.state(["disabled" if month == date.min else "!disabled"])
            following.state(["disabled" if month == date.max.replace(day=1) else "!disabled"])
            month_days = calendar.Calendar().itermonthdays(month.year, month.month)
            for button, day in zip_longest(day_buttons, month_days, fillvalue=0):
                if day:
                    value = month.replace(day=day)
                    button.configure(text=str(day), command=lambda value=value: select(value), takefocus=True)
                    button.state(["!disabled"])
                else:
                    button.configure(text="", command="", takefocus=False)
                    button.state(["disabled"])

        today_button = ttk.Button(frame, text="Use Today", command=lambda: select(None))
        today_button.grid(row=8, column=0, columnspan=7, pady=(8, 0))
        dialog.bind("<Escape>", lambda _: dialog.destroy())
        render_month()
        dialog.wait_visibility()
        dialog.grab_set()
        today_button.focus_set()

    def validated_url(self):
        url = self.url.get().strip()
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname or any(ch.isspace() for ch in url):
            raise ValueError("Paste a valid HTTP or HTTPS video URL.")
        return url

    def check_info(self):
        try:
            url = self.validated_url()
        except ValueError as error:
            messagebox.showerror("Check Info", str(error), parent=self.root)
            return
        self.clear_info()
        self.start_job("Checking video info…", self.check_video, url)

    def download_media(self):
        clip_range = None
        queued_ranges = ()
        try:
            url = self.validated_url()
            if not self.entire_video.get():
                queued_ranges = tuple(self.clip_queue)
                if not queued_ranges:
                    clip_range = self.entered_clip_range()
            folder_text = self.folder.get()
            folder = Path(folder_text).expanduser().absolute()
            if not folder_text.strip() or (not folder.is_dir() and folder != self.downloads_folder):
                raise ValueError("Choose an existing output folder.")
            if not all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe")):
                raise ValueError("Install ffmpeg and ffprobe and make sure they are on your PATH.")
        except (ValueError, OSError, RuntimeError) as error:
            messagebox.showerror(self.download_button.cget("text"), str(error), parent=self.root)
            return
        save = self.save_batch if queued_ranges else self.save_media
        ranges = queued_ranges or clip_range
        if folder.parts[-2:] == OUTPUT_SUBFOLDER.parts:
            download_folder = folder
        elif folder.name == OUTPUT_SUBFOLDER.parts[0]:
            download_folder = folder / OUTPUT_SUBFOLDER.name
        else:
            download_folder = folder / OUTPUT_SUBFOLDER
        dated_folder = download_folder / (self.selected_date or date.today()).isoformat()
        self.start_job("Preparing download…", save, url, ranges, dated_folder, self.audio_only.get(), self.video_info)

    def start_job(self, status, job, *args):
        if not shutil.which("yt-dlp"):
            messagebox.showerror("Missing yt-dlp", "Install yt-dlp and make sure it is on your PATH.", parent=self.root)
            return
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")
        self.check_button.state(["disabled"])
        self.download_button.state(["disabled"])
        self.busy = True
        self.update_scope()
        self.status.set(status)
        self.progress.start()
        Thread(target=self.run_job, args=(job, args)).start()

    def run_job(self, job, args):
        try:
            status = job(*args)
        except (OSError, ValueError, RuntimeError) as error:
            self.events.put(("log", f"Error: {error}\n"))
            status = "Operation failed. See the activity log."
        self.events.put(("done", status))

    def run_yt_dlp(self, args, capture_json=False, cwd=None):
        command = ["yt-dlp", "--ignore-config", "--no-playlist", "--playlist-items", "1", "--color", "never", *args]
        return self.run_command(command, capture_json=capture_json, cwd=cwd)

    def run_command(self, command, capture_json=False, cwd=None):
        with self.process_lock:
            if self.closing:
                raise RuntimeError("Application is closing.")
            process = subprocess.Popen(
                command, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE if capture_json else subprocess.STDOUT,
                stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace", start_new_session=True,
            )
            self.process = process

        try:
            with process:
                if capture_json:
                    output, warnings = process.communicate()
                    if warnings:
                        self.events.put(("log", warnings))
                else:
                    output = None
                    for line in process.stdout:
                        if line.startswith(SAVED_PREFIX):
                            output = json.loads(line[len(SAVED_PREFIX):])
                        else:
                            self.events.put(("log", line))
                    process.wait()
                if process.returncode:
                    raise RuntimeError(f"{command[0]} exited with status {process.returncode}.")
                return output
        finally:
            with self.process_lock:
                self.process = None

    def fetch_info(self, url):
        output = self.run_yt_dlp(["--skip-download", "--flat-playlist", "--dump-single-json", "--", url], capture_json=True)
        info = json.loads(output)
        if not isinstance(info, dict) or "entries" in info:
            raise ValueError("Use a URL for a single video.")
        duration = info.get("duration")
        if not isinstance(duration, (int, float)) or not math.isfinite(duration) or duration <= 0:
            duration = None
        video_info = (url, info.get("title") or "Untitled", duration, info.get("is_live"))
        self.events.put(("info", video_info))
        return video_info

    def check_video(self, url):
        self.fetch_info(url)
        return "Video info loaded"

    def inspect_media(self, path, audio_only):
        output = self.run_command([
            "ffprobe", "-v", "error", "-of", "json",
            "-show_entries", "format=duration:stream=codec_type:stream_disposition=attached_pic",
            str(path),
        ], capture_json=True)
        info = json.loads(output)
        stream_types = {
            stream.get("codec_type") for stream in info.get("streams", [])
            if not stream.get("disposition", {}).get("attached_pic")
        }
        try:
            duration = float(info.get("format", {}).get("duration", 0))
        except (TypeError, ValueError):
            duration = 0
        required_stream = "audio" if audio_only else "video"
        if not math.isfinite(duration) or duration <= 0 or required_stream not in stream_types:
            raise ValueError(f"The downloaded file contains no playable {required_stream}.")
        return stream_types

    def recorded_video_info(self, url, video_info):
        if video_info is None:
            video_info = self.fetch_info(url)
        if video_info[3]:
            raise ValueError("Use a recorded video instead of a live stream.")
        return video_info

    def save_batch(self, url, ranges, dated_folder, audio_only, video_info):
        video_info = self.recorded_video_info(url, video_info)
        saved = 0
        for index, clip_range in enumerate(ranges, start=1):
            if self.closing:
                break
            label = f"clip {index} of {len(ranges)}"
            self.events.put(("log", f"\n{label.capitalize()} ({format_range(clip_range)})\n"))
            try:
                self.save_media(url, clip_range, dated_folder, audio_only, video_info, label)
            except (OSError, ValueError, RuntimeError) as error:
                self.events.put(("log", f"Error saving {label}: {error}\n"))
            else:
                self.events.put(("clip_saved", clip_range))
                saved += 1
        noun = "clip" if len(ranges) == 1 else "clips"
        return f"Saved {saved} of {len(ranges)} queued {noun}"

    def save_media(self, url, clip_range, dated_folder, audio_only, video_info, progress_label=None):
        _, _, duration, _ = self.recorded_video_info(url, video_info)
        media = "audio" if audio_only else "video"
        if clip_range is not None:
            media = "clip"
            start, end = clip_range
            if duration is not None and (start >= duration or end > math.ceil(duration)):
                raise ValueError(f"Choose a range within the video duration ({format_timestamp(duration)}).")
        download_folder = dated_folder.parent
        download_folder.mkdir(parents=True, exist_ok=True)
        label = progress_label or media
        self.events.put(("status", f"Downloading {label}…"))
        with TemporaryDirectory(prefix=".clipper-", dir=download_folder) as staging:
            path = self.run_yt_dlp(make_download_args(url, clip_range, audio_only), cwd=staging)
            source = Path(staging) / path if path else None
            if source is None or not source.is_file():
                raise RuntimeError("yt-dlp did not report an output file.")
            self.events.put(("status", f"Checking {label}…"))
            stream_types = self.inspect_media(source, audio_only)
            dated_folder.mkdir(exist_ok=True)
            for copy_number in count(1):
                suffix = "" if copy_number == 1 else f" ({copy_number})"
                destination = dated_folder / f"{source.stem}{suffix}{source.suffix}"
                try:
                    destination.touch(exist_ok=False)
                except FileExistsError:
                    continue
                break
            try:
                source.replace(destination)
            except OSError:
                destination.unlink(missing_ok=True)
                raise
        self.events.put(("log", f"Saved to {destination}\n"))
        if not audio_only and "audio" not in stream_types:
            self.events.put(("log", "Warning: This MP4 has no audio track.\n"))
            return f"{media.capitalize()} saved without audio"
        return f"{media.capitalize()} saved"

    def poll_events(self):
        lines = []
        for _ in range(100):
            try:
                kind, value = self.events.get_nowait()
            except Empty:
                break
            if kind == "log":
                lines.append(value)
            elif kind == "info":
                url, title, duration, _ = value
                if self.url.get().strip() == url:
                    self.video_info = value
                    self.video_title.set(title)
                    self.duration.set(format_timestamp(duration) if duration is not None else "Unavailable")
            elif kind == "status":
                self.status.set(value)
            elif kind == "clip_saved":
                self.clip_queue.remove(value)
                self.refresh_queue()
            elif kind == "done":
                self.status.set(value)
                self.progress.stop()
                self.check_button.state(["!disabled"])
                self.download_button.state(["!disabled"])
                self.busy = False
                self.update_scope()
        if lines:
            follow = self.log.yview()[1] >= 1
            self.log.configure(state="normal")
            self.log.insert("end", "".join(lines))
            self.log.configure(state="disabled")
            if follow:
                self.log.see("end")
        self.root.after(75, self.poll_events)

    def close(self):
        with self.process_lock:
            self.closing = True
            if self.process is not None:
                try:
                    os.killpg(self.process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    Clipper(root)
    root.mainloop()
