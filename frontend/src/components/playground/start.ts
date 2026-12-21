import type { WorkspaceJob, ChatDetail } from "@/lib/api/generated";
import type { Photo } from "@/components/media/image-inputs";
import type { PlaygroundDefaults } from "./links";
import type { Line, Options } from "./model";

export type Start = {
  chat?: ChatDetail;
  options: Options;
  token?: string;
  draft?: string;
  messages?: Line[];
  source?: Photo;
  from?: WorkspaceJob;
  origin?: string;
} & PlaygroundDefaults;
