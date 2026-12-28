"""Plan scene boundaries from raw generated speech before fixed-slot conformance."""

from fractions import Fraction
from math import ceil
from pathlib import Path

from videogenome.blueprint import validate_blueprint
from videogenome.compiler import ProductionError
from videogenome.render import probe


def plan_narration_timing(blueprint: dict, clips: dict[str, Path]) -> dict:
    """Return a JSON-compatible plan without moving any picture, tracks or cues.

    Clips are raw generated audio files keyed by the track's input_ref.
    """
    if errors := validate_blueprint(blueprint):
        raise ProductionError("Invalid blueprint: " + "; ".join(errors))

    fps = blueprint["output"]["fps"]
    tracks = {track["id"]: track for track in blueprint.get("timeline", {}).get("audio_tracks", [])}
    nominal_start = 0
    planned_start = 0
    scenes = []
    overages = []
    for scene in blueprint["scenes"]:
        duration = scene["duration_frames"]
        planned_duration = duration
        detail = {}
        if timing := scene.get("narration_timing"):
            track = tracks[timing["track"]]
            slot = track["input_ref"]
            if slot not in clips:
                raise ProductionError(f"Missing raw narration for input {slot!r}")
            metadata = probe(clips[slot])
            audio = next((s for s in metadata.get("streams", []) if s.get("codec_type") == "audio"), {})
            try:
                if audio.get("duration_ts") is not None and audio.get("time_base"):
                    seconds = int(audio["duration_ts"]) * Fraction(audio["time_base"])
                else:
                    seconds = Fraction(audio["duration"])
            except (KeyError, TypeError, ValueError, ZeroDivisionError) as exc:
                raise ProductionError(f"Cannot measure narration input {slot!r}") from exc
            if seconds <= 0:
                raise ProductionError(f"Narration input {slot!r} must have positive duration")
            speech_frames = ceil(seconds * fps)
            lead = track["start_frame"] - nominal_start
            required = lead + speech_frames + timing["pause_frames"]
            if required > timing["max_frames"]:
                overages.append(f"{slot!r} exceeds scene {scene['id']!r} by "
                                f"{required - timing['max_frames']} frame(s)")
            planned_duration = max(timing["min_frames"], required)
            detail = {"input_ref": slot, "speech_frames": speech_frames, "lead_frames": lead,
                      "pause_frames": planned_duration - lead - speech_frames}
        scenes.append({"scene_id": scene["id"], "start_frame": planned_start,
                       "duration_frames": planned_duration, **detail})
        nominal_start += duration
        planned_start += planned_duration
    if overages:
        raise ProductionError("Narration timing exceeds scene limits: " + "; ".join(overages))
    return {"fps": fps, "total_frames": planned_start, "scenes": scenes}
