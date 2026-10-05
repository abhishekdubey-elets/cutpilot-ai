"use client";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiDelete, apiGet, apiPatch, apiPost } from "@/lib/api";
import type { CutoutBackground, Job, ThumbAspect, ThumbTemplate, ThumbnailDesign } from "@/lib/types";
import { useJobsStore } from "@/stores/jobs";

export const THUMB_TEMPLATES: { id: ThumbTemplate; label: string; hint: string }[] = [
  { id: "bold", label: "Bold", hint: "huge outlined caps" },
  { id: "split", label: "Split", hint: "colour panel + subject" },
  { id: "boxed", label: "Boxed", hint: "tilted labels" },
  { id: "minimal", label: "Minimal", hint: "clean title bar" },
];
export const THUMB_ASPECTS: { id: ThumbAspect; label: string; hint: string }[] = [
  { id: "16:9", label: "YouTube", hint: "1280×720" },
  { id: "9:16", label: "Shorts / Reels", hint: "1080×1920" },
  { id: "1:1", label: "Square", hint: "1080×1080" },
];
export const THUMB_ACCENTS = ["#FFD400", "#FF3B30", "#00E5FF", "#7CFF4F", "#FF7A00", "#B388FF", "#FFFFFF"];

export type DesignPatch = Partial<{
  headline: string; highlight: string | null; template: ThumbTemplate; aspect: ThumbAspect; side: string; accent: string; text_color: string; zoom: number; enhance: boolean; frame_asset_id: string;
  cutout: boolean; background: CutoutBackground; outline: "none" | "white" | "accent"; glow: boolean; subject_scale: number; text_behind: boolean;
}>;

export const CUTOUT_BACKGROUNDS: { id: CutoutBackground; label: string }[] = [
  { id: "blur", label: "Blur" },
  { id: "dim", label: "Dim" },
  { id: "color", label: "Colour" },
  { id: "gradient", label: "Gradient" },
  { id: "original", label: "Original" },
];

const key = (projectId: string) => ["thumbnail-designs", projectId];

export function useThumbnailDesigns(projectId: string, enabled = true) {
  return useQuery({ queryKey: key(projectId), queryFn: () => apiGet<ThumbnailDesign[]>(`/projects/${projectId}/thumbnail-designs`), enabled });
}

export function useThumbnailMutations(projectId: string) {
  const qc = useQueryClient();
  const upsertMany = useJobsStore((s) => s.upsertMany);
  const replace = (d: ThumbnailDesign) => qc.setQueryData<ThumbnailDesign[]>(key(projectId), (old) => (old ? old.map((x) => (x.id === d.id ? d : x)) : [d]));
  const invalidate = () => qc.invalidateQueries({ queryKey: key(projectId) });
  const generate = useMutation({
    mutationFn: (body: { count: number; aspect: ThumbAspect; headline?: string | null; templates?: ThumbTemplate[] }) => apiPost<{ jobs: Job[] }>(`/projects/${projectId}/thumbnail-designs/generate`, body),
    onSuccess: (res) => upsertMany(res.jobs),
  });
  const update = useMutation({
    mutationFn: ({ id, ...body }: { id: string } & DesignPatch) => apiPatch<ThumbnailDesign>(`/projects/${projectId}/thumbnail-designs/${id}`, body),
    onSuccess: replace,
  });
  const duplicate = useMutation({ mutationFn: (id: string) => apiPost<ThumbnailDesign>(`/projects/${projectId}/thumbnail-designs/${id}/duplicate`), onSuccess: invalidate });
  const use = useMutation({
    mutationFn: (id: string) => apiPost<ThumbnailDesign>(`/projects/${projectId}/thumbnail-designs/${id}/use`),
    onSuccess: () => {
      invalidate();
      qc.invalidateQueries({ queryKey: ["projects"] });
      qc.invalidateQueries({ queryKey: ["project", projectId] });
    },
  });
  const remove = useMutation({ mutationFn: (id: string) => apiDelete(`/projects/${projectId}/thumbnail-designs/${id}`), onSuccess: invalidate });
  return { generate, update, duplicate, use, remove };
}
