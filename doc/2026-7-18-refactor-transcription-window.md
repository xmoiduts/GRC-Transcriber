Refactor Transcription Window
===

goal: redo transcription window, enhance user experience of transcoding(or not), log observing, external tool invocation, etc.

# Current status:
- When we work on youtube webm (yt-dlp) videos, transcription often recognizes audio slices as "needs transcoding" because of @transcriber_code/todo.md (FYI only, may not use its fix plan). That is, when a slice is being evaluated, it just get simple metadata probing to see if there is an oversize for whisper API.
- all slicing tasks dump their logs into one log container GUI element, hard to watch.
- external tool call buttons (open in cursor, open in vscode, etc) is not displayed before all slices are successful, means if there is any failure, the buttons will not be displayed.

# working plan:
- audio size logic redo:
  when evaluating a slice size, simple probe (as is) length and size first, when size is exceeding the limit (where stores the limit?), traverse on the actual audio frames to calculate its size.  
  when to run this logic? it's when the slicing plan is sent to the `transcription new` tab. A check should automatically run on the slicing plan. so, there should be a GUI element of "checking audio size to decide transcoding" colored at {note} or {warning} level putting under the slicer GUI element.  
  This procedure does not block the transcribe button, hovering on the button will still highlight the related audio slices, however, the execution ofeach subtask of "transcribing a slice" will be gated by the audio size check. That is, if user hits transcribe button, the subtask will be initiated and waiting for the audio size check to finish, if the check is "copy", then subtask will be executed of "ffmpeg acodec copy", other scenarios:
  - transcoding: audio length not exceeding soft limit, but byte-size exceeding soft limit, then subtask will be executed at "ffmpeg acodec copy -b:a 128k -vn"(example, flags may vary)
- logging GUI optimization:
  When subtasks of slice transcription is being initiated, run a "groupped" logging container[s] gui element, containing a tab and a log displaying area to replace the current single logging container.
    - tab: titled {<start>s-<end>s} taskname.
    - has color identical to slicer GUI element, we have been coloring slices to show lifecycle status. 
    - {question: can we find the doc/comment for slicer color lifecycle?}
    - tab amounts may be too many, should be horizontal scrollable
- ffmpeg disable header flags.
- expernal tool buttons GUI optimization:
  no longer display in log container, but add a bar between log container and bottom row, once subtasks are launched, buttons should be displayed.