"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, Check, Copy, Film, Loader2, Pencil, RefreshCw, Trash2, Upload, Wand2 } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Badge, Progress } from "@/components/ui/misc";
import { Slider } from "@/components/ui/slider";
import { Switch } from "@/components/ui/switch";
import { ApiError, apiUrl } from "@/lib/api";
import { useAssets } from "@/lib/assets";
import { STYLE_COMPONENTS, type StyleComponent, useStyleMutations, useStyleProfiles } from "@/lib/styles";
import type { StyleProfile, StyleProfileData } from "@/lib/types";
import { cn, formatDuration } from "@/lib/utils";
import { useEditorStore } from "@/stores/editor";
import { useJobsStore } from "@/stores/jobs";

const errMsg = (e: unknown) => (e instanceof ApiError ? e.message : "Something went wrong");
const PACING_LABEL: Record<string, string> = { slow: "Slow", medium: "Medium", fast: "Fast", very_fast: "Very fast" };

export function StyleDialog({ projectId, open, onOpenChange }: { projectId: string; open: boolean; onOpenChange: (o: boolean) => void }) {
  const { data: profiles } = useStyleProfiles();
  const m = useStyleMutations(projectId);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [upload, setUpload] = useState<{ name: string; progress: number } | null>(null);
  const [dragging, setDragging] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const first = profiles?.[0];
    if (open && !selectedId && first) setSelectedId(first.id);
  }, [open, profiles, selectedId]);
  const selected = profiles?.find((p) => p.id === selectedId) ?? null;

  const learn = (file: File | undefined) => {
    if (!file) return;
    if (!file.type.startsWith("video/") && !/\.(mp4|mov|m4v|webm|mkv)$/i.test(file.name)) {
      toast.error("Pick a video file to learn the style from");
      return;
    }
    setUpload({ name: file.name, progress: 0 });
    m.learn.mutate(
      { file, onProgress: (progress) => setUpload({ name: file.name, progress }) },
      {
        onSuccess: (p) => {
          setUpload(null);
          setSelectedId(p.id);
          toast.success("Reference uploaded — learning its editing style…");
        },
        onError: (e) => {
          setUpload(null);
          toast.error(errMsg(e));
        },
      },
    );
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-[920px] gap-0 p-0">
        <DialogHeader className="border-b border-border px-5 py-4">
          <DialogTitle className="flex items-center gap-2"><Wand2 className="size-4 text-accent" /> Edit like this</DialogTitle>
          <DialogDescription>
            Upload a video whose editing you like. CutPilot measures its pacing, jump cuts, zooms, captions, B-roll, music level, color and intro/outro, saves that as a reusable style, and restyles your footage as a proposal you can preview before applying.
          </DialogDescription>
        </DialogHeader>
        <div className="grid h-[min(640px,72vh)] grid-cols-[250px_1fr]">
          <aside className="flex min-h-0 flex-col border-r border-border bg-panel">
            <div className="p-3">
              <button
                type="button"
                onClick={() => fileRef.current?.click()}
                onDragOver={(e) => { e.preventDefault(); setDragging(true); }}
                onDragLeave={() => setDragging(false)}
                onDrop={(e) => { e.preventDefault(); setDragging(false); learn(e.dataTransfer.files?.[0]); }}
                disabled={!!upload}
                className={cn("flex w-full flex-col items-center gap-1 rounded-md border border-dashed px-3 py-4 text-center text-[12px] transition-colors", dragging ? "border-accent bg-accent/10" : "border-border-strong hover:border-accent hover:bg-accent/5")}
              >
                {upload ? (
                  <>
                    <span className="w-full truncate text-fg-muted">{upload.name}</span>
                    <Progress value={Math.round(upload.progress * 100)} className="mt-1 h-1 w-full" />
                    <span className="text-[10.5px] text-fg-subtle">Uploading {Math.round(upload.progress * 100)}%</span>
                  </>
                ) : (
                  <>
                    <Upload className="size-4 text-accent" />
                    <span className="font-medium">Add a reference video</span>
                    <span className="text-[10.5px] text-fg-subtle">drop a file or click — it stays off your timeline</span>
                  </>
                )}
              </button>
              <input ref={fileRef} type="file" accept="video/*" className="hidden" onChange={(e) => { learn(e.target.files?.[0]); e.target.value = ""; }} />
            </div>
            <div className="px-3 pb-1 text-[11px] font-semibold uppercase tracking-wider text-fg-subtle">Your styles · {profiles?.length ?? 0}</div>
            <ul className="min-h-0 flex-1 space-y-1 overflow-y-auto px-2 pb-3">
              {profiles?.map((p) => (
                <li key={p.id}>
                  <button type="button" onClick={() => setSelectedId(p.id)} className={cn("flex w-full items-center gap-2 rounded-md border p-1.5 text-left transition-colors", p.id === selectedId ? "border-accent bg-accent/10" : "border-transparent hover:bg-panel-2")}>
                    <Thumb profile={p} className="h-9 w-14" />
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-[12px] font-medium">{p.name}</span>
                      <span className="block truncate text-[10.5px] text-fg-subtle">
                        {p.status === "ready" ? `${PACING_LABEL[p.profile.pacing ?? ""] ?? ""} · ${p.profile.average_shot_duration?.toFixed(1)}s shots` : p.status === "failed" ? "Analysis failed" : "Analyzing…"}
                      </span>
                    </span>
                    {p.status !== "ready" && p.status !== "failed" && <Loader2 className="size-3.5 animate-spin text-fg-subtle" />}
                  </button>
                </li>
              ))}
              {!profiles?.length && <li className="px-2 py-3 text-[11.5px] text-fg-subtle">No styles yet. Styles are saved to your account and work in every project.</li>}
            </ul>
          </aside>
          <section className="min-h-0 overflow-y-auto">
            {selected ? (
              <StyleDetail key={selected.id} projectId={projectId} profile={selected} onApplied={() => onOpenChange(false)} onDeleted={() => setSelectedId(null)} />
            ) : (
              <div className="flex h-full flex-col items-center justify-center gap-2 p-8 text-center text-[12.5px] text-fg-muted">
                <Film className="size-6 text-fg-subtle" />
                <p className="max-w-sm">Pick a style on the left, or add a reference video — a creator you like, a past video of yours, or an ad whose rhythm you want.</p>
              </div>
            )}
          </section>
        </div>
      </DialogContent>
    </Dialog>
  );
}

function Thumb({ profile, className }: { profile: StyleProfile; className?: string }) {
  const [broken, setBroken] = useState(false);
  const src = apiUrl(profile.thumbnail_url);
  return (
    <span className={cn("grid shrink-0 place-items-center overflow-hidden rounded bg-elevated", className)}>
      {/* eslint-disable-next-line @next/next/no-img-element -- authenticated API thumbnails, not static assets */}
      {src && !broken ? <img src={src} alt="" className="size-full object-cover" onError={() => setBroken(true)} /> : <Film className="size-3.5 text-fg-subtle" />}
    </span>
  );
}

function StyleDetail({ projectId, profile, onApplied, onDeleted }: { projectId: string; profile: StyleProfile; onApplied: () => void; onDeleted: () => void }) {
  const m = useStyleMutations(projectId);
  const set = useEditorStore((s) => s.set);
  const timelineId = useEditorStore((s) => s.timelineId);
  const job = useJobsStore((s) => (profile.job_id ? s.jobs[profile.job_id] : undefined));
  const { data: assets } = useAssets(projectId);
  const [editing, setEditing] = useState(false);
  const [name, setName] = useState(profile.name);
  const [intensity, setIntensity] = useState(100);
  const [enabled, setEnabled] = useState<Record<StyleComponent, boolean>>(() => Object.fromEntries(STYLE_COMPONENTS.map((c) => [c.key, true])) as Record<StyleComponent, boolean>);
  const p = profile.profile as StyleProfileData;
  const hasMusic = assets?.some((a) => a.kind === "music");

  const rename = () => {
    setEditing(false);
    if (name.trim() && name.trim() !== profile.name) m.update.mutate({ id: profile.id, name: name.trim() }, { onError: (e) => toast.error(errMsg(e)) });
  };
  const apply = () =>
    m.apply.mutate(
      { id: profile.id, intensity: intensity / 100, timeline_id: timelineId, ...enabled },
      {
        onSuccess: () => {
          onApplied();
          set({ rightTab: "chat" });
          toast.success(`Restyling your footage like “${profile.name}” — review the proposal in the chat`);
        },
        onError: (e) => toast.error(errMsg(e)),
      },
    );

  return (
    <div className="space-y-4 p-5 text-[12px]">
      <div className="flex items-start gap-3">
        <Thumb profile={profile} className="h-16 w-28" />
        <div className="min-w-0 flex-1">
          {editing ? (
            <Input autoFocus value={name} onChange={(e) => setName(e.target.value)} onBlur={rename} onKeyDown={(e) => { if (e.key === "Enter") rename(); if (e.key === "Escape") { setName(profile.name); setEditing(false); } }} className="h-7 text-[13px]" maxLength={120} />
          ) : (
            <button type="button" className="group flex items-center gap-1.5 text-left text-[14px] font-semibold" onClick={() => setEditing(true)}>
              {profile.name} <Pencil className="size-3 text-fg-subtle opacity-0 group-hover:opacity-100" />
            </button>
          )}
          <div className="mt-0.5 truncate text-[11px] text-fg-subtle">
            from {profile.source_filename}{profile.source_duration ? ` · ${formatDuration(profile.source_duration)}` : ""}
          </div>
          {profile.status === "ready" && p.summary && <p className="mt-1.5 leading-relaxed text-fg-muted">{p.summary}</p>}
        </div>
        <div className="flex shrink-0 gap-1">
          {profile.status === "failed" && <Button size="xs" variant="secondary" loading={m.reanalyze.isPending} onClick={() => m.reanalyze.mutate(profile.id, { onError: (e) => toast.error(errMsg(e)) })}><RefreshCw /> Retry</Button>}
          <Button size="icon-xs" variant="ghost" title="Delete style" loading={m.remove.isPending} onClick={() => { if (window.confirm(`Delete the style “${profile.name}”?`)) m.remove.mutate(profile.id, { onSuccess: onDeleted, onError: (e) => toast.error(errMsg(e)) }); }}><Trash2 /></Button>
        </div>
      </div>

      {profile.status === "waiting" || profile.status === "analyzing" ? (
        <div className="rounded-md border border-border bg-panel-2 p-4">
          <div className="mb-2 flex items-center gap-2 font-medium"><Loader2 className="size-3.5 animate-spin text-accent" /> {profile.status === "waiting" ? "Processing the upload…" : job?.message || "Measuring cuts, zooms and captions…"}</div>
          <Progress value={Math.round((job?.progress ?? 0) * 100)} className="h-1" />
          <p className="mt-2 text-[11px] text-fg-subtle">Shots, jump cuts and punch-ins, zoom moves, burned-in captions, face presence (for B-roll), color, pauses and the music bed are measured from the video itself; the AI only names the style and describes the caption look.</p>
        </div>
      ) : profile.status === "failed" ? (
        <div className="flex items-start gap-2 rounded-md border border-danger/30 bg-danger/10 p-3 text-danger"><AlertTriangle className="mt-0.5 size-3.5 shrink-0" /> {profile.error || "The analysis failed."}</div>
      ) : (
        <>
          <Metrics p={p} />
          <Transitions mix={p.transitions} />
          {p.notes?.length > 0 && (
            <div>
              <h4 className="mb-1 text-[11px] font-semibold uppercase tracking-wider text-fg-subtle">How it&apos;s edited</h4>
              <ul className="space-y-0.5 text-fg-muted">{p.notes.map((n, i) => <li key={i}>• {n}</li>)}</ul>
            </div>
          )}
          <StyleJson profile={profile} />
          <div className="rounded-md border border-accent/40 bg-accent/5 p-3">
            <div className="mb-2 flex items-center justify-between">
              <h4 className="text-[12.5px] font-semibold">Apply to my footage</h4>
              <span className="text-[11px] text-fg-subtle">every change is a reviewable proposal</span>
            </div>
            <div className="grid grid-cols-3 gap-x-4 gap-y-1.5">
              {STYLE_COMPONENTS.map((c) => (
                <label key={c.key} className="flex cursor-pointer items-start gap-2" title={c.hint}>
                  <Switch checked={enabled[c.key]} onCheckedChange={(v) => setEnabled((s) => ({ ...s, [c.key]: v }))} className="mt-0.5" />
                  <span><span className="block">{c.label}</span><span className="block text-[10.5px] text-fg-subtle">{c.hint}</span></span>
                </label>
              ))}
            </div>
            <div className="mt-3 grid grid-cols-[110px_1fr_44px] items-center gap-3">
              <span className="text-fg-muted">Intensity</span>
              <Slider value={[intensity]} min={25} max={100} step={5} onValueChange={(v) => setIntensity(v[0] ?? 100)} />
              <span className="text-right text-mono text-fg-subtle">{intensity}%</span>
            </div>
            {p.music_presence && enabled.music && !hasMusic && (
              <div className="mt-2 text-[11px] text-warning">The reference has a music bed{p.music_to_voice_db != null ? ` ${Math.abs(p.music_to_voice_db).toFixed(0)} dB under the voice` : ""}. Upload a music track to this project to match it.</div>
            )}
            <div className="mt-3 flex justify-end">
              <Button onClick={apply} loading={m.apply.isPending} disabled={!Object.values(enabled).some(Boolean)}><Wand2 /> Edit my footage like this</Button>
            </div>
          </div>
        </>
      )}
    </div>
  );
}

function Tile({ label, value, sub }: { label: string; value: React.ReactNode; sub?: React.ReactNode }) {
  return (
    <div className="rounded-md border border-border bg-panel-2 px-2.5 py-2">
      <div className="text-[10.5px] uppercase tracking-wider text-fg-subtle">{label}</div>
      <div className="mt-0.5 text-[13px] font-semibold">{value}</div>
      {sub && <div className="truncate text-[10.5px] text-fg-subtle">{sub}</div>}
    </div>
  );
}

function Metrics({ p }: { p: StyleProfileData }) {
  const perMin = (x: number) => `${(x * 60).toFixed(x * 60 >= 10 ? 0 : 1)}/min`;
  const swatch = useMemo(() => {
    // Visual hint of the look: hue from warmth, saturation & lightness from the measured values.
    const hue = 210 - Math.max(-30, Math.min(30, p.color.warmth)) * 4;
    return `hsl(${hue} ${Math.round(Math.min(1, p.color.saturation * 1.6) * 100)}% ${Math.round(25 + p.color.brightness * 45)}%)`;
  }, [p.color]);
  return (
    <div className="grid grid-cols-4 gap-2">
      <Tile label="Pacing" value={PACING_LABEL[p.pacing] ?? p.pacing} sub={`${p.cuts_per_minute.toFixed(0)} cuts/min`} />
      <Tile label="Avg shot" value={`${p.average_shot_duration.toFixed(1)}s`} sub={`median ${p.median_shot_duration.toFixed(1)}s`} />
      <Tile label="Jump cuts" value={perMin(p.jump_cut_frequency)} sub={p.punch_in_ratio > 0 ? `${Math.round(p.punch_in_ratio * 100)}% punch in ×${p.punch_in_scale.toFixed(2)}` : "plain cuts"} />
      <Tile label="Zooms" value={perMin(p.smooth_zoom_frequency)} sub={p.smooth_zoom_frequency > 0 ? `to ×${p.zoom_scale.toFixed(2)}` : "none"} />
      <Tile
        label="Captions"
        value={p.caption.style === "none" ? "None" : <span className="capitalize">{p.caption.style}</span>}
        sub={p.caption.style === "none" ? undefined : (
          <span className="inline-flex items-center gap-1">
            {p.caption.position} · {p.caption.words_per_cue} words{p.caption.uppercase ? " · CAPS" : ""}
            {p.caption.highlight_color && <span className="inline-block size-2 rounded-full" style={{ background: p.caption.highlight_color }} />}
          </span>
        )}
      />
      <Tile label="B-roll" value={<span className="capitalize">{p.broll_density}</span>} sub={p.talking_head ? `${Math.round(p.broll_ratio * 100)}% of runtime` : "no on-camera speaker"} />
      <Tile label="Music" value={p.music_presence ? <span className="capitalize">{p.music_intensity}</span> : "None"} sub={p.music_to_voice_db != null ? `${Math.abs(p.music_to_voice_db).toFixed(0)} dB under voice` : undefined} />
      <Tile label="Look" value={<span className="inline-flex items-center gap-1.5"><span className="inline-block size-3 rounded-sm border border-border" style={{ background: swatch }} /> <span className="truncate text-[12px] capitalize">{p.color.look.split(",")[0]}</span></span>} sub={p.color.look} />
      <Tile label="Pauses kept" value={`≤ ${p.pause_target.toFixed(1)}s`} sub={`speech ${Math.round(p.speech_ratio * 100)}% of runtime`} />
      <Tile label="Framing" value={<span className="capitalize">{p.framing}</span>} sub={p.talking_head ? "talking head" : "no face on camera"} />
      <Tile label="Intro" value={<span className="capitalize">{p.intro.style.replace("_", " ")}</span>} sub={`first shot ${p.intro.hook_seconds.toFixed(1)}s`} />
      <Tile label="Outro" value={<span className="capitalize">{p.outro.style.replace("_", " ")}</span>} sub={p.loudness_lufs != null ? `${p.loudness_lufs.toFixed(0)} LUFS` : undefined} />
    </div>
  );
}

const MIX = [
  { key: "cut", label: "Cuts", cls: "bg-fg-muted" },
  { key: "jump_cut", label: "Jump cuts", cls: "bg-accent" },
  { key: "crossfade", label: "Crossfades", cls: "bg-info" },
  { key: "fade_black", label: "Dips to black", cls: "bg-warning" },
] as const;

function Transitions({ mix }: { mix: StyleProfileData["transitions"] }) {
  return (
    <div>
      <h4 className="mb-1 text-[11px] font-semibold uppercase tracking-wider text-fg-subtle">Transitions</h4>
      <div className="flex h-2 overflow-hidden rounded-full bg-border">
        {MIX.map((x) => (mix[x.key] > 0 ? <div key={x.key} className={x.cls} style={{ width: `${mix[x.key] * 100}%` }} title={`${x.label} ${Math.round(mix[x.key] * 100)}%`} /> : null))}
      </div>
      <div className="mt-1 flex flex-wrap gap-x-3 text-[10.5px] text-fg-subtle">
        {MIX.map((x) => <span key={x.key} className="inline-flex items-center gap-1"><span className={cn("inline-block size-2 rounded-full", x.cls)} /> {x.label} {Math.round(mix[x.key] * 100)}%</span>)}
      </div>
    </div>
  );
}

function StyleJson({ profile }: { profile: StyleProfile }) {
  const [copied, setCopied] = useState(false);
  const json = useMemo(() => JSON.stringify(profile.profile, null, 2), [profile.profile]);
  return (
    <details className="rounded-md border border-border bg-panel-2">
      <summary className="flex cursor-pointer items-center justify-between px-3 py-2 text-[11.5px] text-fg-muted">
        Style profile JSON
        <Button size="xs" variant="ghost" onClick={(e) => { e.preventDefault(); navigator.clipboard?.writeText(json).then(() => { setCopied(true); setTimeout(() => setCopied(false), 1500); }); }}>
          {copied ? <Check /> : <Copy />} {copied ? "Copied" : "Copy"}
        </Button>
      </summary>
      <pre className="max-h-56 overflow-auto border-t border-border px-3 py-2 text-[10.5px] leading-snug text-fg-muted">{json}</pre>
    </details>
  );
}

export function StyleBadge({ name }: { name: string }) {
  return <Badge variant="default" className="gap-1"><Wand2 className="size-3" /> {name}</Badge>;
}
