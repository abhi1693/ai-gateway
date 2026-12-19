# Plan a video, then render an approved draft

The client supplies the brief, keeps draft history and decides when to spend money on a render. These two optional workspace routes keep the same API calls independent of the underlying model IDs.

| Route | Target | Result |
| --- | --- | --- |
| [`route/video-plan`](video-plan.json) | `openai` subscription pool, Terra then Astra at medium effort | An editable JSON brief. Astra can cover for an unavailable Terra before dispatch. |
| [`route/video-render`](video-render.json) | `openai-apikey` connection, GPT-6.3 Astra | An MP4 when the client explicitly requests video. OpenAI charges for the model and hosted container. |

Each route allows one model call per request. Neither starts the other. Enforce approval in your app. For separate permissions, restrict the planning token to `video-plan` and give a `video-render` token only to the server that checks approval.

## 1. Request or revise a draft

Send this body to `POST /v1/chat/completions`. The route supplies the [output schema](video-plan.json) and validates the response. Omit `response_format` and `reasoning_effort`.

```json
{
  "model": "route/video-plan",
  "messages": [
    {"role": "user", "content": "Plan a silent three-second landscape animation of a comet over a lake. Suggest a visual style and a closing shot."}
  ]
}
```

Parse `choices[0].message.content` as JSON. The brief includes a concept, visual style, timed scenes, on-screen copy, script, suggested music, review notes, a draft `render_prompt` and a `video` object. The client can edit the draft directly. For an assisted revision, call the same route with the prior draft as an assistant message and the requested changes as the next user message. In Jobs, use **Send follow-up** to revise the plan.

Check facts and scene timing in the client. Update the prompt after edits and present the exact prompt, aspect ratio and duration for approval together. Script and music are creative suggestions. This renderer cannot guarantee a soundtrack or inspect a website.

## 2. Render the approved version

Start a new job with one approved user message and the approved `video` settings. Always include `"modalities": ["video"]`. Without that field the model can return ordinary text. In Jobs, choose **Video (.mp4)** for `route/video-render`.

```json
{
  "model": "route/video-render",
  "messages": [
    {"role": "user", "content": "Animate a gold comet arcing across an indigo sky above a lake. End with sparks reflected on the water. Silent, no text."}
  ],
  "modalities": ["video"],
  "video": {"aspect_ratio": "16:9", "duration": 3}
}
```

1. Check the exact body with `POST /v1/chat/completions/validate`. Require `valid: true` and an eligible candidate. Preflight performs no inference.
2. Save an `Idempotency-Key` for this approved version and submit the same body to `POST /v1/jobs`. Reuse the key and unchanged body if the response is lost. A deliberate new render needs a new key.
3. Follow the [job status and result](../../docs/api-v1.md#background-inference). Save the MP4 from `choices[0].message.videos[0].video_url.url` before expiry.

## Install in another workspace

The files are opt-in. Adjust the pool, connection and model IDs to match the destination workspace. Enable OpenAI-hosted video on the direct API key connection. Use `OPTIONS /v1/chat/completions?model=route/video-render` after installation to check the video variant. Keep the planner's duration and aspect ratio choices aligned with that variant.

From the repository root, set `WORKSPACE` and `REVISION` to the workspace ID and current revision. Preview each policy first.

```sh
name=video-plan
docker compose exec -T router router-admin --workspace "$WORKSPACE" apply-route "$name" --revision "$REVISION" < "examples/video/$name.json"
```

Add `--apply` after the revision to save. Use the returned revision for the next route and repeat with `name=video-render`. Apply changes between jobs because the token API checks workspace revisions.
