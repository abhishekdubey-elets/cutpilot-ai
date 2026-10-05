"use client";
import { useEffect, useMemo, useState } from "react";
import { Check, Copy, Download, ImageIcon, Layers, Loader2, RefreshCw, Scissors, Sparkles, Star, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Badge, Progress } from "@/components/ui/misc";
import { Slider } from "@/components/ui/slider";
import { Switch } from "@/components/ui/switch";
import { useAIStatus } from "@/lib/analysis";
import { ApiError, apiUrl } from "@/lib/api";
import { useCreatorMutations, useThumbnails } from "@/lib/creator";
import { CUTOUT_BACKGROUNDS, THUMB_ACCENTS, THUMB_ASPECTS, THUMB_TEMPLATES, type DesignPatch, useThumbnailDesigns, useThumbnailMutations } from "@/lib/thumbnails";
import type { ThumbAspect, ThumbnailDesign } from "@/lib/types";
import { cn, formatTime } from "@/lib/utils";
import { useJobsStore } from "@/stores/jobs";

const errMsg = (e: unknown) => (e instanceof ApiError ? e.message : "Something went wrong");
const FACTOR_LABEL: Record<string, string> = { frame: "Frame quality", subject: "Subject size", text_size: "Text size", brevity: "Brevity", colour_pop: "Colour pop", clarity: "Clarity" };
const aspectClass = (a: string) => (a === "9:16" ? "aspect-[9/16]" : a === "1:1" ? "aspect-square" : "aspect-video");

export function ThumbnailStudio({ projectId, open, onOpenChange }: { projectId: string; open: boolean; onOpenChange: (o: boolean) => void }) {
  const { data: designs } = useThumbnailDesigns(projectId, open);
  const { data: ai } = useAIStatus(projectId);
  const m = useThumbnailMutations(projectId);
  const running = useJobsStore((s) => Object.values(s.jobs).find((j) => j.project_id === projectId && j.type === "THUMBNAIL_DESIGN" && (j.status === "QUEUED" || j.status === "RUNNING")));
  const [aspect, setAspect] = useState<ThumbAspect>("16:9");
  const [count, setCount] = useState(4);
  const [headline, setHeadline] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const bestId = useMemo(() => (designs?.length ? designs.reduce((a, b) => (b.score > a.score ? b : a)).id : null), [designs]);
  useEffect(() => {
    if (!open || !designs?.length) return;
    if (!selectedId || !designs.some((d) => d.id === selectedId)) setSelectedId(bestId);
  }, [open, designs, selectedId, bestId]);
  const selected = designs?.find((d) => d.id === selectedId) ?? null;

  const generate = () =>
    m.generate.mutate(
      { count, aspect, headline: headline.trim() || null },
      { onSuccess: () => toast.success("Designing thumbnails — picking frames and writing headlines…"), onError: (e) => toast.error(errMsg(e)) },
    );

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-[1040px] gap-0 p-0">
        <DialogHeader className="border-b border-border px-5 py-4">
          <DialogTitle className="flex items-center gap-2"><ImageIcon className="size-4 text-accent" /> Thumbnail studio</DialogTitle>
          <DialogDescription>
            CutPilot scores every candidate frame (sharpness, exposure, face, framing, room for text), writes short click-worthy headlines from what the video says, and designs several looks. Tweak any of them — every change re-renders instantly.
          </DialogDescription>
        </DialogHeader>
        <div className="grid h-[min(680px,76vh)] grid-cols-[280px_1fr]">
          <aside className="flex min-h-0 flex-col border-r border-border bg-panel">
            <div className="space-y-2.5 border-b border-border p-3 text-[12px]">
              <div className="grid grid-cols-3 gap-1">
                {THUMB_ASPECTS.map((a) => (
                  <button key={a.id} type="button" onClick={() => setAspect(a.id)} className={cn("rounded-md border px-1.5 py-1.5 text-center transition-colors", aspect === a.id ? "border-accent bg-accent/10" : "border-border bg-panel-2 hover:border-border-strong")}>
                    <div className="text-[11.5px] font-medium">{a.label}</div>
                    <div className="text-[10px] text-fg-subtle">{a.id}</div>
                  </button>
                ))}
              </div>
              <Input value={headline} onChange={(e) => setHeadline(e.target.value)} maxLength={80} placeholder={ai?.configured ? "Headline (optional — AI writes options)" : "Headline (optional)"} className="h-7 text-[12px]" />
              <div className="flex items-center gap-2">
                <span className="text-fg-muted">Variants</span>
                {[2, 4, 6].map((n) => (
                  <button key={n} type="button" onClick={() => setCount(n)} className={cn("h-6 w-7 rounded border text-[11px]", count === n ? "border-accent bg-accent/10" : "border-border")}>{n}</button>
                ))}
                <Button size="sm" className="ml-auto" onClick={generate} loading={m.generate.isPending} disabled={!!running}><Sparkles /> Generate</Button>
              </div>
              {running && (
                <div>
                  <div className="mb-1 flex items-center gap-1.5 text-[11px] text-fg-muted"><Loader2 className="size-3 animate-spin" /> {running.message || "Designing…"}</div>
                  <Progress value={Math.round((running.progress ?? 0) * 100)} className="h-1" />
                </div>
              )}
            </div>
            <div className="min-h-0 flex-1 overflow-y-auto p-2">
              {designs?.length ? (
                <div className="grid grid-cols-2 gap-2">
                  {designs.map((d) => (
                    <button key={d.id} type="button" onClick={() => setSelectedId(d.id)} className={cn("group relative overflow-hidden rounded-md border text-left", d.id === selectedId ? "border-accent ring-1 ring-accent" : "border-border hover:border-border-strong")}>
                      <div className={cn("w-full bg-elevated", aspectClass(d.aspect))}>
                        {/* eslint-disable-next-line @next/next/no-img-element -- authenticated API image */}
                        <img src={apiUrl(d.image_url)} alt={d.headline} className="size-full object-cover" loading="lazy" />
                      </div>
                      <div className="absolute left-1 top-1 flex gap-1">
                        {d.id === bestId && <Badge variant="success" className="px-1 py-0 text-[9.5px]"><Star className="size-2.5" /> Best</Badge>}
                        {d.is_project_thumbnail && <Badge variant="default" className="px-1 py-0 text-[9.5px]"><Check className="size-2.5" /> Project</Badge>}
                      </div>
                      <div className="flex items-center justify-between px-1.5 py-1 text-[10px] text-fg-subtle">
                        <span className="capitalize">{d.template} · {d.aspect}</span>
                        <span className="text-mono">{Math.round(d.score * 100)}</span>
                      </div>
                    </button>
                  ))}
                </div>
              ) : (
                <div className="p-3 text-[11.5px] text-fg-subtle">{running ? "Your first designs will appear here in a few seconds." : "Pick a format and press Generate. Works best after Analyze (key moments and headline ideas come from the transcript)."}</div>
              )}
            </div>
          </aside>
          <section className="min-h-0 overflow-y-auto">
            {selected ? (
              <DesignEditor key={selected.id} projectId={projectId} design={selected} onDeleted={() => setSelectedId(null)} />
            ) : (
              <div className="flex h-full flex-col items-center justify-center gap-2 p-8 text-center text-[12.5px] text-fg-muted">
                <ImageIcon className="size-6 text-fg-subtle" />
                <p className="max-w-sm">Generate a set of thumbnails, then refine the one you like: headline, highlighted word, layout, colour, framing and frame.</p>
              </div>
            )}
          </section>
        </div>
      </DialogContent>
    </Dialog>
  );
}

function DesignEditor({ projectId, design, onDeleted }: { projectId: string; design: ThumbnailDesign; onDeleted: () => void }) {
  const m = useThumbnailMutations(projectId);
  const { data: frames } = useThumbnails(projectId);
  const creator = useCreatorMutations(projectId);
  const [headline, setHeadline] = useState(design.headline);
  const [zoom, setZoom] = useState(design.spec.zoom ?? 1);
  const [subjectScale, setSubjectScale] = useState(design.spec.subject_scale ?? 1);
  useEffect(() => setHeadline(design.headline), [design.headline]);

  const patch = (body: DesignPatch) => m.update.mutate({ id: design.id, ...body }, { onError: (e) => toast.error(errMsg(e)) });
  const commitHeadline = () => {
    const h = headline.trim();
    if (h && h !== design.headline) patch({ headline: h, highlight: null });
  };
  const words = design.headline.split(/\s+/).filter(Boolean);
  const highlighted = new Set((design.factors.layout?.highlight ?? []).map((w) => w.toLowerCase()));
  const norm = (w: string) => w.toLowerCase().replace(/[^a-z0-9]/g, "");
  const accent = design.spec.accent ?? "#FFD400";
  const side = design.spec.side ?? "auto";
  const sides = design.aspect === "9:16" ? ["auto", "top", "bottom"] : ["auto", "left", "right", "top", "bottom"];
  const busy = m.update.isPending;

  return (
    <div className="grid grid-cols-[1fr_300px] gap-4 p-4 text-[12px]">
      <div className="min-w-0 space-y-3">
        <div className={cn("relative mx-auto overflow-hidden rounded-lg border border-border bg-elevated shadow-lg", aspectClass(design.aspect), design.aspect === "9:16" ? "max-h-[520px]" : design.aspect === "1:1" ? "max-w-[460px]" : "w-full")}>
          {/* eslint-disable-next-line @next/next/no-img-element -- authenticated API image */}
          <img src={apiUrl(design.image_url)} alt={design.headline} className="size-full object-cover" />
          {busy && <div className="absolute inset-0 grid place-items-center bg-black/30"><Loader2 className="size-6 animate-spin text-white" /></div>}
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <Button size="sm" asChild><a href={apiUrl(`/api/projects/${projectId}/thumbnail-designs/${design.id}/image?download=true&v=${design.revision}`)} download><Download /> Download JPG</a></Button>
          <Button size="sm" variant={design.is_project_thumbnail ? "secondary" : "ghost"} loading={m.use.isPending} onClick={() => m.use.mutate(design.id, { onSuccess: () => toast.success("Set as the project thumbnail"), onError: (e) => toast.error(errMsg(e)) })}>
            <Check /> {design.is_project_thumbnail ? "Project thumbnail" : "Use as project thumbnail"}
          </Button>
          {design.cutout_url && (
            <Button size="sm" variant="ghost" asChild title="The subject with a transparent background"><a href={apiUrl(design.cutout_url)} download><Scissors /> Cut-out PNG</a></Button>
          )}
          <Button size="sm" variant="ghost" loading={m.duplicate.isPending} onClick={() => m.duplicate.mutate(design.id, { onSuccess: () => toast.success("Duplicated — tweak the copy"), onError: (e) => toast.error(errMsg(e)) })}><Copy /> Duplicate</Button>
          <Button size="sm" variant="ghost" className="ml-auto" loading={m.remove.isPending} onClick={() => { if (window.confirm("Delete this thumbnail?")) m.remove.mutate(design.id, { onSuccess: onDeleted, onError: (e) => toast.error(errMsg(e)) }); }}><Trash2 /></Button>
        </div>
        <div className="rounded-md border border-border bg-panel-2 p-2.5">
          <div className="mb-1.5 flex items-center justify-between">
            <span className="text-[11px] font-semibold uppercase tracking-wider text-fg-subtle">Quality score</span>
            <span className="text-mono text-[13px] font-semibold">{Math.round(design.score * 100)}</span>
          </div>
          <div className="grid grid-cols-2 gap-x-4 gap-y-1">
            {Object.entries(FACTOR_LABEL).map(([k, label]) => (
              <div key={k} className="flex items-center gap-1.5 text-[10.5px]">
                <span className="w-20 truncate text-fg-subtle">{label}</span>
                <div className="h-1 flex-1 overflow-hidden rounded-full bg-border-strong/60"><div className="h-full bg-accent" style={{ width: `${Math.round((Number(design.factors[k]) || 0) * 100)}%` }} /></div>
              </div>
            ))}
          </div>
        </div>
      </div>

      <div className="space-y-3">
        <Field label="Headline">
          <Input value={headline} onChange={(e) => setHeadline(e.target.value)} onBlur={commitHeadline} onKeyDown={(e) => { if (e.key === "Enter") commitHeadline(); }} maxLength={80} className="h-7 text-[12.5px]" />
          <div className="mt-1 text-[10.5px] text-fg-subtle">2–5 words read best at phone size. Click a word to colour it:</div>
          <div className="mt-1 flex flex-wrap gap-1">
            {words.map((w, i) => (
              <button key={`${w}-${i}`} type="button" onClick={() => patch({ highlight: w })} className={cn("rounded border px-1.5 py-0.5 text-[11px]", highlighted.has(norm(w)) ? "border-transparent text-black" : "border-border hover:border-border-strong")} style={highlighted.has(norm(w)) ? { background: accent } : undefined}>{w}</button>
            ))}
          </div>
        </Field>
        <Field label="Layout">
          <div className="grid grid-cols-2 gap-1">
            {THUMB_TEMPLATES.map((t) => (
              <button key={t.id} type="button" onClick={() => patch({ template: t.id })} className={cn("rounded-md border px-2 py-1.5 text-left", design.template === t.id ? "border-accent bg-accent/10" : "border-border hover:border-border-strong")}>
                <div className="text-[12px] font-medium">{t.label}</div>
                <div className="text-[10px] text-fg-subtle">{t.hint}</div>
              </button>
            ))}
          </div>
        </Field>
        <div className="rounded-md border border-border bg-panel-2 p-2.5">
          <label className="flex items-center justify-between">
            <span className="flex items-center gap-1.5 font-medium"><Layers className="size-3.5 text-accent" /> Cut out subject</span>
            <Switch checked={!!design.spec.cutout} onCheckedChange={(v) => patch({ cutout: v })} />
          </label>
          {design.spec.subject && !design.spec.subject.usable && (
            <div className="mt-1 text-[10.5px] text-warning">No clear subject found in this frame — try another frame.</div>
          )}
          {design.spec.cutout && (
            <div className="mt-2 space-y-2">
              <div>
                <div className="mb-1 text-[10.5px] text-fg-subtle">Background</div>
                <div className="flex flex-wrap gap-1">
                  {CUTOUT_BACKGROUNDS.map((b) => (
                    <button key={b.id} type="button" onClick={() => patch({ background: b.id })} className={cn("rounded border px-2 py-0.5 text-[11px]", (design.spec.background ?? "blur") === b.id ? "border-accent bg-accent/10" : "border-border")}>{b.label}</button>
                  ))}
                </div>
              </div>
              <div>
                <div className="mb-1 text-[10.5px] text-fg-subtle">Outline</div>
                <div className="flex gap-1">
                  {(["white", "accent", "none"] as const).map((o) => (
                    <button key={o} type="button" onClick={() => patch({ outline: o })} className={cn("flex-1 rounded border px-1 py-0.5 text-[11px] capitalize", (design.spec.outline ?? "white") === o ? "border-accent bg-accent/10" : "border-border")}>{o}</button>
                  ))}
                </div>
              </div>
              <div>
                <div className="mb-1 text-[10.5px] text-fg-subtle">Subject size ×{subjectScale.toFixed(2)}</div>
                <Slider value={[subjectScale]} min={1} max={1.4} step={0.02} onValueChange={(v) => setSubjectScale(v[0] ?? 1)} onValueCommit={(v) => patch({ subject_scale: v[0] ?? 1 })} />
              </div>
              <label className="flex items-center justify-between text-[11.5px]"><span>Accent glow</span><Switch checked={design.spec.glow ?? true} onCheckedChange={(v) => patch({ glow: v })} /></label>
              <label className="flex items-center justify-between text-[11.5px]">
                <span>Text behind subject</span>
                <Switch checked={!!design.spec.text_behind} onCheckedChange={(v) => patch({ text_behind: v })} />
              </label>
              {design.spec.text_behind && design.factors.layout && design.factors.layout.text_behind === false && (
                <div className="text-[10.5px] text-fg-subtle">The subject would hide most of the headline here, so it stays in front. Try text position Top or a smaller subject.</div>
              )}
            </div>
          )}
        </div>
        <Field label="Format">
          <div className="flex gap-1">
            {THUMB_ASPECTS.map((a) => (
              <button key={a.id} type="button" onClick={() => patch({ aspect: a.id, side: "auto" })} className={cn("flex-1 rounded border px-1 py-1 text-[11px]", design.aspect === a.id ? "border-accent bg-accent/10" : "border-border")}>{a.id}</button>
            ))}
          </div>
        </Field>
        <Field label="Text position">
          <div className="flex gap-1">
            {sides.map((s) => (
              <button key={s} type="button" onClick={() => patch({ side: s })} className={cn("flex-1 rounded border px-1 py-1 text-[11px] capitalize", side === s ? "border-accent bg-accent/10" : "border-border")}>{s}</button>
            ))}
          </div>
        </Field>
        <Field label="Accent colour">
          <div className="flex flex-wrap items-center gap-1.5">
            {THUMB_ACCENTS.map((c) => (
              <button key={c} type="button" title={c} onClick={() => patch({ accent: c })} className={cn("size-6 rounded-full border-2", accent.toUpperCase() === c ? "border-fg" : "border-transparent")} style={{ background: c }} />
            ))}
            <input type="color" value={accent} onChange={(e) => patch({ accent: e.target.value.toUpperCase() })} className="h-6 w-8 cursor-pointer rounded border border-border bg-transparent" title="Custom colour" />
          </div>
        </Field>
        <Field label={`Punch-in ×${zoom.toFixed(2)}`}>
          <Slider value={[zoom]} min={1} max={2} step={0.05} onValueChange={(v) => setZoom(v[0] ?? 1)} onValueCommit={(v) => patch({ zoom: v[0] ?? 1 })} />
        </Field>
        <label className="flex items-center justify-between">
          <span className="text-fg-muted">Enhance image <span className="text-[10.5px] text-fg-subtle">(contrast, colour, clarity, vignette)</span></span>
          <Switch checked={design.spec.enhance ?? true} onCheckedChange={(v) => patch({ enhance: v })} />
        </label>
        <Field label="Frame">
          <div className="grid grid-cols-3 gap-1">
            {frames?.candidates.map((f) => (
              <button key={f.asset_id} type="button" onClick={() => patch({ frame_asset_id: f.asset_id })} className={cn("relative overflow-hidden rounded border", design.frame_asset_id === f.asset_id ? "border-accent ring-1 ring-accent" : "border-border hover:border-border-strong")} title={`${formatTime(f.time)} · score ${Math.round(f.score * 100)}`}>
                {/* eslint-disable-next-line @next/next/no-img-element -- authenticated API image */}
                <img src={apiUrl(f.url)} alt="" className="aspect-video w-full object-cover" loading="lazy" />
                <span className="absolute bottom-0 right-0 bg-black/60 px-1 text-[9px] text-white">{formatTime(f.time)}</span>
              </button>
            ))}
          </div>
          <Button size="xs" variant="ghost" className="mt-1" loading={creator.generateThumbnails.isPending} onClick={() => creator.generateThumbnails.mutate(undefined, { onSuccess: () => toast.success("Scoring more frames…"), onError: (e) => toast.error(errMsg(e)) })}><RefreshCw /> Find more frames</Button>
        </Field>
      </div>
    </div>
  );
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <div className="mb-1 text-[11px] font-semibold uppercase tracking-wider text-fg-subtle">{label}</div>
      {children}
    </div>
  );
}
