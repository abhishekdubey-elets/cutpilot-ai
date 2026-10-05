"use client";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiDelete, apiGet, apiPatch, apiPost } from "@/lib/api";
import { uploadFile } from "@/lib/assets";
import type { ChatMessage, ChatSession, StyleProfile, StyleProfileData } from "@/lib/types";
import { useJobsStore } from "@/stores/jobs";

export const STYLE_COMPONENTS = [
  { key: "pacing", label: "Pacing", hint: "tighten pauses, drop filler words" },
  { key: "jump_cuts", label: "Jump cuts & punch-ins", hint: "cut to the reference shot length" },
  { key: "zooms", label: "Emphasis zooms", hint: "on key sentences" },
  { key: "captions", label: "Captions", hint: "same look and words per cue" },
  { key: "broll", label: "B-roll", hint: "as often as the reference" },
  { key: "music", label: "Music level", hint: "bed at the same level under the voice" },
  { key: "color", label: "Color look", hint: "match saturation, contrast, warmth" },
  { key: "transitions", label: "Transitions", hint: "at real scene changes" },
  { key: "intro_outro", label: "Intro & outro", hint: "fades, hook advice" },
] as const;
export type StyleComponent = (typeof STYLE_COMPONENTS)[number]["key"];

const busy = (p: StyleProfile) => p.status === "waiting" || p.status === "analyzing";

export function useStyleProfiles() {
  return useQuery({
    queryKey: ["style-profiles"],
    queryFn: () => apiGet<StyleProfile[]>("/style-profiles"),
    refetchInterval: (q) => (q.state.data?.some(busy) ? 3000 : false),
  });
}

export function useStyleProfile(id: string | null) {
  return useQuery({
    queryKey: ["style-profiles", id],
    queryFn: () => apiGet<StyleProfile>(`/style-profiles/${id}`),
    enabled: !!id,
    refetchInterval: (q) => (q.state.data && busy(q.state.data) ? 3000 : false),
  });
}

export function useStyleMutations(projectId: string) {
  const qc = useQueryClient();
  const upsert = useJobsStore((s) => s.upsert);
  const invalidate = () => qc.invalidateQueries({ queryKey: ["style-profiles"] });

  /** Upload a reference video (kept out of the timeline) and start learning its style. */
  const learn = useMutation({
    mutationFn: async ({ file, name, onProgress }: { file: File; name?: string; onProgress?: (f: number) => void }) => {
      const { asset } = await uploadFile(projectId, file, { kind: "reference", onProgress: (f) => onProgress?.(f) }).promise;
      return apiPost<StyleProfile>(`/projects/${projectId}/style-profiles`, { asset_id: asset.id, name: name || null });
    },
    onSuccess: (p) => {
      if (p.job_id) upsert({ id: p.job_id, project_id: projectId, type: "STYLE_ANALYSIS", status: "QUEUED", progress: 0, message: "" });
      invalidate();
    },
  });
  const learnFromAsset = useMutation({
    mutationFn: (assetId: string) => apiPost<StyleProfile>(`/projects/${projectId}/style-profiles`, { asset_id: assetId }),
    onSuccess: invalidate,
  });
  const apply = useMutation({
    mutationFn: ({ id, ...body }: { id: string; intensity: number; timeline_id?: string | null } & Partial<Record<StyleComponent, boolean>>) =>
      apiPost<{ session: ChatSession; assistant_message: ChatMessage; job_id: string }>(`/projects/${projectId}/style-profiles/${id}/apply`, body),
    onSuccess: (res) => {
      upsert({ id: res.job_id, project_id: projectId, type: "STYLE_APPLY", status: "QUEUED", progress: 0, message: "" });
      qc.invalidateQueries({ queryKey: ["chat", projectId] });
    },
  });
  const update = useMutation({
    mutationFn: ({ id, ...body }: { id: string; name?: string; profile?: Partial<StyleProfileData> }) => apiPatch<StyleProfile>(`/style-profiles/${id}`, body),
    onSuccess: invalidate,
  });
  const remove = useMutation({ mutationFn: (id: string) => apiDelete(`/style-profiles/${id}`), onSuccess: invalidate });
  const reanalyze = useMutation({ mutationFn: (id: string) => apiPost<StyleProfile>(`/style-profiles/${id}/reanalyze`), onSuccess: invalidate });
  return { learn, learnFromAsset, apply, update, remove, reanalyze };
}
