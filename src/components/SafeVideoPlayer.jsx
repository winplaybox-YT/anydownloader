import { useEffect, useRef, useState } from 'react';
import { Pause, Play, RotateCcw, RotateCw, Volume2, VolumeX } from 'lucide-react';

function formatTime(seconds) {
  const value = Number.isFinite(seconds) && seconds > 0 ? seconds : 0;
  return `${Math.floor(value / 60)}:${String(Math.floor(value % 60)).padStart(2, '0')}`;
}

export default function SafeVideoPlayer({ src, className = '', onLoadedMetadata, videoClassName = '' }) {
  const videoRef = useRef(null);
  const lastVolumeRef = useRef(1);
  const [currentTime, setCurrentTime] = useState(0);
  const [duration, setDuration] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [muted, setMuted] = useState(false);
  const [volume, setVolume] = useState(1);

  useEffect(() => {
    const video = videoRef.current;
    if (video) {
      video.pause();
      try { video.currentTime = 0; } catch {}
      video.volume = 1;
      video.muted = false;
    }
    lastVolumeRef.current = 1;
    setCurrentTime(0);
    setDuration(0);
    setPlaying(false);
    setMuted(false);
    setVolume(1);
  }, [src]);

  function togglePlayback() {
    const video = videoRef.current;
    if (!video) return;
    if (video.paused) video.play().catch(() => setPlaying(false));
    else video.pause();
  }

  function seekBy(seconds) {
    const video = videoRef.current;
    if (!video) return;
    video.currentTime = Math.max(0, Math.min(video.duration || 0, video.currentTime + seconds));
    setCurrentTime(video.currentTime);
  }

  function setVideoVolume(value) {
    const video = videoRef.current;
    const nextVolume = Number(value);
    setVolume(nextVolume);
    setMuted(nextVolume === 0);
    if (nextVolume > 0) lastVolumeRef.current = nextVolume;
    if (video) {
      video.volume = nextVolume;
      video.muted = nextVolume === 0;
    }
  }

  function toggleMute() {
    const video = videoRef.current;
    if (!video) return;
    const nextMuted = !video.muted;
    if (!nextMuted && video.volume === 0) {
      video.volume = lastVolumeRef.current;
      setVolume(lastVolumeRef.current);
    }
    video.muted = nextMuted;
    setMuted(nextMuted);
  }

  return (
    <div
      className={`relative overflow-hidden ${className}`}
      onContextMenu={(event) => event.preventDefault()}
    >
      <video
        ref={videoRef}
        src={src}
        playsInline
        preload="metadata"
        controlsList="nodownload noplaybackrate noremoteplayback"
        disablePictureInPicture
        disableRemotePlayback
        onContextMenu={(event) => event.preventDefault()}
        onClick={togglePlayback}
        onLoadedMetadata={(event) => {
          setDuration(Number.isFinite(event.currentTarget.duration) ? event.currentTarget.duration : 0);
          onLoadedMetadata?.(event);
        }}
        onTimeUpdate={(event) => setCurrentTime(event.currentTarget.currentTime)}
        onPlay={() => setPlaying(true)}
        onPause={() => setPlaying(false)}
        onEnded={() => setPlaying(false)}
        onVolumeChange={(event) => {
          setMuted(event.currentTarget.muted);
          setVolume(event.currentTarget.volume);
        }}
        className={`block w-full h-auto ${videoClassName}`}
      />
      {!playing && (
        <div className="pointer-events-none absolute inset-0 flex items-center justify-center text-white drop-shadow-lg">
          <Play className="h-14 w-14 fill-current" aria-hidden="true" />
        </div>
      )}
      <div
        className="absolute inset-x-0 bottom-0 flex items-center gap-1.5 bg-gradient-to-t from-black/90 via-black/65 to-transparent px-2 pb-2 pt-7 text-white sm:gap-2 sm:px-3 sm:pb-3"
        onClick={(event) => event.stopPropagation()}
      >
        <button
          type="button"
          aria-label={playing ? 'Pause video' : 'Play video'}
          onClick={togglePlayback}
          className="shrink-0 rounded p-1 hover:bg-white/15"
        >
          {playing ? <Pause className="h-5 w-5" /> : <Play className="h-5 w-5" />}
        </button>
        <button
          type="button"
          aria-label="Back 10 seconds"
          onClick={() => seekBy(-10)}
          className="shrink-0 rounded p-1 hover:bg-white/15"
        >
          <RotateCcw className="h-4 w-4" />
        </button>
        <button
          type="button"
          aria-label="Forward 10 seconds"
          onClick={() => seekBy(10)}
          className="shrink-0 rounded p-1 hover:bg-white/15"
        >
          <RotateCw className="h-4 w-4" />
        </button>
        <input
          type="range"
          aria-label="Seek video"
          min="0"
          max={duration || 0}
          step="0.1"
          value={Math.min(currentTime, duration || 0)}
          onChange={(event) => {
            const nextTime = Number(event.target.value);
            if (videoRef.current) videoRef.current.currentTime = nextTime;
            setCurrentTime(nextTime);
          }}
          className="min-w-0 flex-1 accent-white"
        />
        <span className="shrink-0 whitespace-nowrap text-[10px] font-medium tabular-nums sm:text-xs">
          {formatTime(currentTime)} / {formatTime(duration)}
        </span>
        <button
          type="button"
          aria-label={muted ? 'Unmute video' : 'Mute video'}
          onClick={toggleMute}
          className="shrink-0 rounded p-1 hover:bg-white/15"
        >
          {muted ? <VolumeX className="h-4 w-4" /> : <Volume2 className="h-4 w-4" />}
        </button>
        <input
          type="range"
          aria-label="Volume"
          min="0"
          max="1"
          step="0.05"
          value={muted ? 0 : volume}
          onChange={(event) => setVideoVolume(event.target.value)}
          className="hidden w-16 accent-white sm:block"
        />
      </div>
    </div>
  );
}
