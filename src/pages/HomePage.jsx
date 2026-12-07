import React from 'react';
import { Link } from 'react-router-dom';
import { AudioLines, ArrowRight, LayoutDashboard } from 'lucide-react';
import DownloaderPage from './DownloaderPage.jsx';
import InstallAppButton from '../components/InstallAppButton.jsx';

export default function HomePage() {
  return (
    <>
      <div className="max-w-4xl mx-auto px-4 sm:px-6 pt-4">
        <Link to="/voice-to-text"
          className="flex items-center gap-2 w-full sm:w-fit mx-auto rounded-full border border-[var(--border)] bg-[var(--surface)] hover:bg-[var(--bg-alt)] px-4 py-2 text-sm text-[var(--text)] transition-colors">
          <AudioLines className="w-4 h-4 shrink-0" />
          <span className="px-1.5 py-0.5 rounded text-[10px] font-black uppercase bg-[var(--accent-bg)] text-[var(--accent)]">New</span>
          <span className="truncate"><strong>Voice to Text with AI</strong><span className="hidden sm:inline"> - record, upload or paste a reel link</span></span>
          <ArrowRight className="w-4 h-4 shrink-0 ml-auto sm:ml-0" />
        </Link>
      </div>
      <div className="mx-auto max-w-4xl px-4 pt-3 sm:px-6">
        <Link to="/dashboard"
          className="flex items-center gap-2 w-full sm:w-fit mx-auto rounded-full border border-[var(--border)] bg-[var(--surface)] hover:bg-[var(--bg-alt)] px-4 py-2 text-sm text-[var(--text)] transition-colors">
          <LayoutDashboard className="w-4 h-4 shrink-0" />
          <span className="truncate"><strong>Creator dashboard</strong><span className="hidden sm:inline"> - credits, renders and billing</span></span>
          <ArrowRight className="w-4 h-4 shrink-0 ml-auto sm:ml-0" />
        </Link>
      </div>
      <div className="mx-auto max-w-4xl px-4 pt-3 sm:px-6 flex justify-center"><InstallAppButton /></div>
      <DownloaderPage
        title="Save any video or photo from a link"
        subtitle="Paste a link from YouTube, Instagram, TikTok, Facebook, X and more. Pick a quality and download. Free, with no sign-up."
      />
    </>
  );
}
