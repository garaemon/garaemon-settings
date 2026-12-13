;;; my-forge-ediff-review.el --- Comment on GitHub PRs from ediff -*- lexical-binding: t; -*-

;;; Commentary:
;; Companion to `my-magit-ediff' for reviewing forge pull requests in a
;; true side-by-side view.  While walking through hunks in ediff, capture
;; per-line comments against the PR's head commit, then submit them as a
;; single GitHub PR review (event = COMMENT / APPROVE / REQUEST_CHANGES).
;;
;; Data model:
;;   All review state lives in one global plist,
;;   `my-forge-ediff-review--session' (nil when no review is active):
;;
;;     (:owner "..." :repo "..." :num N :title "..." :body "..."
;;      :base-rev "<sha>" :head-rev "<sha>" :host nil
;;      :comments (COMMENT ...) :conversation (POST ...))
;;
;;   Each pending comment is itself a plist:
;;
;;     (:path "rel/path" :line N :side "LEFT"|"RIGHT" :body "markdown")
;;
;;   :side is "LEFT" for the base commit and "RIGHT" for the head commit,
;;   matching the GitHub Reviews API.  Where does (:path :line :side) come
;;   from?  Ediff only shows two anonymous buffers, so each revision buffer
;;   is tagged with the buffer locals `my-magit-ediff--buf-file' and
;;   `my-magit-ediff--buf-rev' (set in `my-magit-ediff--create-revision-buffer').
;;   `--current-context' reads those: :path = `--buf-file', :line = point's
;;   line, and :side = `--buf-rev' compared against the session's base/head.
;;   New comments are prepended to :comments and reversed back to insertion
;;   order when listed or submitted.
;;
;; Workflow:
;;   1. `my-forge-ediff-review-start' on a `forge-pullreq' (called by
;;      `my-forge-ediff-pullreq-at-point').  Records the PR context and
;;      launches `my-magit-ediff-all-compare' between base and head.
;;   2. In any ediff revision buffer, `my-forge-ediff-review-add-comment'
;;      grabs the current file/line/side from the buffer locals set by
;;      `my-magit-ediff--create-revision-buffer' and pops up a comment
;;      editor (markdown-mode, `C-c C-c' to save, `C-c C-k' to cancel).
;;   3. `my-forge-ediff-review-list-comments' shows pending comments.
;;   4. `my-forge-ediff-review-submit' POSTs them all as one review via
;;      ghub against /repos/<owner>/<repo>/pulls/<num>/reviews.
;;   5. The conversation pane above the diff shows the PR description
;;      followed by its discussion comments -- GitHub's Conversation tab.
;;      It opens with the review, toggles on `D', reads forge's local
;;      database first and refreshes over GraphQL, so it is readable
;;      offline and current when online.

;;; Code:

(require 'browse-url)
(require 'cl-lib)
(require 'ghub)
(require 'my-magit-ediff)
(require 'my-forge-ediff-review-model)

(defvar my-forge-ediff-review--session nil
  "Plist for the active review session, or nil.
Keys: :owner :repo :num :title :body :head-rev :base-rev :host
:comments :memos :reviewed :existing :commits :conversation
:pr-node-id :reviews :review-decision.  :title and :body are the
PR's title and description, read from forge's local database so they can
be shown while reviewing.  Each comment and memo is a plist with :path
:line :side :body; memos stay local and are never submitted.  :reviewed
is a list of repository-relative file paths the user has flagged as
done.  :existing holds review comments already posted to the PR on
GitHub, fetched once at session start and shown read-only as overlays.
:commits is the PR's commit history, oldest first, read once from local
git at session start; each commit is a plist (:hash :subject).
:conversation holds the PR-level discussion comments, seeded from
forge's local database at session start and refreshed from GitHub when
the conversation buffer is opened; each is a plist (:id :author :body
:created-at :url).  :pr-node-id is the PR's GraphQL node id, learned
from that same fetch and needed by GraphQL mutations.  :reviews holds
the submitted reviews -- each an approval, a change request or a plain
comment, as a plist (:author :state :body :created-at :url :reactions) --
and :review-decision the PR's overall verdict.")

(defvar my-forge-ediff-review--cards-collapsed nil
  "When non-nil, inline comment cards render as one-line summaries.
Shared across every ediff revision buffer of the session so
`my-forge-ediff-review-toggle-cards' folds or unfolds them all at once.
Reset to nil when a session starts so an earlier fold never carries
over into a new review.")

;;;; Ediff control & navigation

;; NOTE: `ediff-window-setup-function' is set to `ediff-setup-windows-plain'
;; in init-editor.el; the in-buffer navigation below depends on it.

(defun my-forge-ediff-review--in-control-buffer (cmd)
  "Run CMD with `ediff-control-buffer' selected as the current buffer."
  (let ((ctrl (and (boundp 'ediff-control-buffer) ediff-control-buffer)))
    (unless (and ctrl (buffer-live-p ctrl))
      (user-error "No active ediff control buffer"))
    (with-current-buffer ctrl
      (call-interactively cmd))))

(defun my-forge-ediff-review-next-diff ()
  "Jump to the next ediff difference from the current revision buffer."
  (interactive)
  (my-forge-ediff-review--in-control-buffer #'ediff-next-difference))

(defun my-forge-ediff-review-prev-diff ()
  "Jump to the previous ediff difference from the current revision buffer."
  (interactive)
  (my-forge-ediff-review--in-control-buffer #'ediff-previous-difference))

(defun my-forge-ediff-review-quit-ediff ()
  "End the current file's ediff session immediately."
  (interactive)
  (let ((ctrl (and (boundp 'ediff-control-buffer) ediff-control-buffer)))
    (unless (and ctrl (buffer-live-p ctrl))
      (user-error "No active ediff control buffer"))
    (with-current-buffer ctrl
      (ediff-really-quit nil))))

(defgroup my-forge-ediff-review nil
  "Review GitHub pull requests from a side-by-side ediff."
  :group 'tools
  :prefix "my-forge-ediff-review-")

;;;; Session lifecycle

(defun my-forge-ediff-review--diff-base (base-rev head-rev)
  "Return the commit to diff HEAD-REV against when reviewing a PR.
GitHub shows a PR as the three-dot diff `base...head', i.e. against the
merge-base where the branch diverged, not against the base branch tip.
Diffing against the tip (a two-dot diff) would fold in commits that landed
on the base branch after the PR forked, inflating the file list with
unrelated changes.  Fall back to BASE-REV when no merge-base is found."
  (or (magit-git-string "merge-base" base-rev head-rev) base-rev))

(defun my-forge-ediff-review--pr-commits (base head)
  "Return the commits of BASE..HEAD as plists (:hash :subject), oldest first.
Read from local git, whose objects were already verified fetched by
`my-forge-ediff-review-start'.  Oldest-first matches the commit list on
GitHub's PR page."
  (delq nil
        (mapcar #'my-forge-ediff-review-model-parse-commit-line
                (magit-git-lines "log" "--reverse" "--format=%h%x00%s"
                                 (concat base ".." head)))))

(defun my-forge-ediff-review--pr-diffstat (base head)
  "Return the per-file diffstat alist between BASE and HEAD.
See `my-forge-ediff-review-model-parse-numstat' for the shape."
  (my-forge-ediff-review-model-parse-numstat
   (or (magit-git-output "diff" "-z" "--numstat" base head) "")))

(defun my-forge-ediff-review-start (pullreq)
  "Start an ediff-based review session for forge PULLREQ.
Verifies that the PR commits are fetched, records the session, and
launches multi-file ediff between PR base and head."
  (unless (forge-pullreq-p pullreq)
    (user-error "Not a forge pull request"))
  (let* ((repo (forge-get-repository pullreq))
         (base-rev (oref pullreq base-rev))
         (head-rev (oref pullreq head-rev)))
    (unless (and base-rev (magit-rev-verify base-rev))
      (user-error "PR base commit %s not fetched; run `forge-pull' first"
                  (or base-rev "<unknown>")))
    (unless (and head-rev (magit-rev-verify head-rev))
      (user-error "PR head commit %s not fetched; run `forge-pull' first"
                  (or head-rev "<unknown>")))
    (when (and my-forge-ediff-review--session
               (plist-get my-forge-ediff-review--session :comments)
               (not (yes-or-no-p
                     (format "Discard %d pending review comment(s)? "
                             (length (plist-get my-forge-ediff-review--session
                                                :comments))))))
      (user-error "Aborted"))
    ;; `:base-rev' must track the diff base so that
    ;; `my-forge-ediff-review--side-for-rev' still maps the base pane to LEFT.
    (let ((diff-base (my-forge-ediff-review--diff-base base-rev head-rev)))
      (setq my-forge-ediff-review--session
            (list :owner (oref repo owner)
                  :repo (oref repo name)
                  :num (oref pullreq number)
                  :title (oref pullreq title)
                  :body (oref pullreq body)
                  :head-rev head-rev
                  :base-rev diff-base
                  :host (my-forge-ediff-review--resolve-host repo)
                  :comments nil
                  :memos nil
                  :reviewed nil
                  :existing nil
                  :commits (my-forge-ediff-review--pr-commits
                            diff-base head-rev)
                  :diffstat (my-forge-ediff-review--pr-diffstat
                             diff-base head-rev)
                  :conversation (my-forge-ediff-review--posts-from-forge
                                 pullreq)
                  :pr-node-id nil
                  :reviews nil
                  :review-decision nil))
      ;; Start every review with cards unfolded; the fold flag is global,
      ;; so without this a stray `c' in an earlier review would leave this
      ;; one showing only one-line summaries.
      (setq my-forge-ediff-review--cards-collapsed nil)
      (message
       "Review session for PR #%s started. C-c M c to comment, C-c M C to submit."
       (oref pullreq number))
      (my-forge-ediff-review--install-sidebar-hooks)
      (my-forge-ediff-review--fetch-existing-threads)
      (my-forge-ediff-review--fetch-conversation)
      (my-forge-ediff-review--fetch-reviews)
      (my-magit-ediff-all-compare diff-base head-rev))))

(defun my-forge-ediff-review--resolve-host (repo)
  "Return the API host to use for REPO, or nil for ghub's default.
Supports both github.com and GitHub Enterprise: the host comes from the
repository's own `apihost' slot, which ghub uses verbatim to build the
REST and GraphQL endpoints (api.github.com for github.com).  Non-GitHub
forges resolve to nil so ghub falls back to its default host."
  (when (and (fboundp 'forge-github-repository-p)
             (forge-github-repository-p repo))
    (my-forge-ediff-review-model-resolve-host (oref repo apihost))))

(defun my-forge-ediff-review--ensure-session ()
  "Signal an error if no review session is active."
  (unless my-forge-ediff-review--session
    (user-error "No active forge ediff review session")))

;;;; Paged GraphQL requests

(defun my-forge-ediff-review--query-all-pages
    (query variables path callback &optional errmsg acc)
  "Run QUERY following PATH's cursor, then hand CALLBACK every node.
VARIABLES is the GraphQL variable alist for the first page; each further
page replaces the `after' cursor in it.  PATH leads from the response
`data' down to the paginated connection, such as (repository pullRequest
comments).  CALLBACK receives (NODES RESPONSE), where RESPONSE is the
last page fetched, so scalar fields sitting beside the connection stay
reachable.  ERRMSG prefixes the message shown when a page fails.

ACC carries the nodes gathered so far across the recursion and is not
meant for callers.  A failed page drops the whole accumulation rather
than reporting it: a list that is silently short but looks complete is
worse than one that is visibly absent."
  (when (fboundp 'ghub-query)
    (ghub-query
      query variables
      :auth 'forge
      :host (plist-get my-forge-ediff-review--session :host)
      :callback
      (lambda (response &rest _)
        (let* ((connection (my-forge-ediff-review-model-connection
                            response path))
               (nodes (append
                       acc
                       (my-forge-ediff-review-model-connection-nodes
                        connection)))
               (cursor (my-forge-ediff-review-model-next-cursor connection)))
          (if cursor
              (my-forge-ediff-review--query-all-pages
               query
               (cons (cons 'after cursor)
                     (assq-delete-all 'after (copy-sequence variables)))
               path callback errmsg nodes)
            (funcall callback nodes response))))
      :errorback (lambda (err &rest _)
                   (message "%s: %S"
                            (or errmsg "GraphQL request failed") err)))))

;;;; PR conversation (description and discussion comments)

(defconst my-forge-ediff-review--conversation-buffer-name
  "*forge-review-conversation*"
  "Name of the read-only buffer showing the PR description and comments.")

(defvar my-forge-ediff-review-conversation-mode-map
  (let ((map (make-sparse-keymap)))
    (define-key map (kbd "g") #'my-forge-ediff-review-show-conversation)
    (define-key map (kbd "o") #'my-forge-ediff-review-open-at-github)
    (define-key map (kbd "q") #'quit-window)
    map)
  "Keys composed over the conversation buffer's major mode.")

(defvar-local my-forge-ediff-review--conversation-ready nil
  "Non-nil once the conversation buffer's mode and keys are installed.
Guards the one-time setup so that refreshing does not compose another
copy of the keymap over the previous one on every `g'.")

(defun my-forge-ediff-review--posts-from-forge (pullreq)
  "Return PULLREQ's conversation comments from forge's local database.
Forge already caches the PR-level discussion as `forge-pullreq-post'
objects, so seeding from it lets the conversation buffer show something
the moment it opens instead of waiting on the network -- and keeps it
readable with no network at all.  The plists match the shape produced by
`my-forge-ediff-review-model-parse-conversation', so the GraphQL refresh
can replace them wholesale.  Any failure, such as a forge too old to
carry the slot, yields nil and leaves the buffer to that refresh."
  (ignore-errors
    (mapcar (lambda (post)
              (list :id (oref post id)
                    :author (or (oref post author) "unknown")
                    :body (oref post body)
                    :created-at (oref post created)
                    :url nil))
            (oref pullreq posts))))

(defconst my-forge-ediff-review--conversation-query
  "query($owner:String!,$repo:String!,$number:Int!,$after:String){
     repository(owner:$owner,name:$repo){
       pullRequest(number:$number){
         id
         comments(first:100,after:$after){
           pageInfo{ hasNextPage endCursor }
           nodes{
             id databaseId body createdAt author{login} url
             reactionGroups{ content reactors{ totalCount } viewerHasReacted }
           }
         }
       }
     }
   }"
  "GraphQL query fetching a PR's conversation comments and its node id.
Fetched a page at a time through `my-forge-ediff-review--query-all-pages',
which supplies $after; it is omitted on the first request, which GitHub
reads as \"from the beginning\".")

(defun my-forge-ediff-review--fetch-conversation ()
  "Fetch the PR's conversation comments and refresh the buffer when they land.
Runs asynchronously; a failure is reported but changes nothing, leaving
whatever forge's local database seeded on screen."
  (let* ((s my-forge-ediff-review--session)
         (num (plist-get s :num)))
    (my-forge-ediff-review--query-all-pages
     my-forge-ediff-review--conversation-query
     `((owner . ,(plist-get s :owner))
       (repo . ,(plist-get s :repo))
       (number . ,num))
     '(repository pullRequest comments)
     (lambda (nodes response)
       (my-forge-ediff-review--on-conversation-fetched nodes response num))
     "Could not fetch PR comments")))

(defun my-forge-ediff-review--on-conversation-fetched (nodes response num)
  "Store conversation NODES from RESPONSE for PR NUM and redraw the buffer.
NUM is the pull request the request was issued for.  A reply can outlive
its session -- the reviewer quits and starts on a different PR while it
is still in flight -- and without this check one PR's discussion would
appear under another PR's title.  RESPONSE is the last page, read only
for the scalar node id beside the connection."
  (when (and my-forge-ediff-review--session
             (equal num (plist-get my-forge-ediff-review--session :num)))
    (setf (plist-get my-forge-ediff-review--session :conversation)
          (my-forge-ediff-review-model-parse-conversation-nodes nodes))
    (setf (plist-get my-forge-ediff-review--session :pr-node-id)
          (my-forge-ediff-review-model-parse-pr-node-id response))
    ;; Redraw only if the buffer is around; never display it, since this
    ;; runs asynchronously and stealing the window mid-review is rude.
    (when (get-buffer my-forge-ediff-review--conversation-buffer-name)
      (my-forge-ediff-review--render-conversation))))

(defconst my-forge-ediff-review--reviews-query
  "query($owner:String!,$repo:String!,$number:Int!,$after:String){
     repository(owner:$owner,name:$repo){
       pullRequest(number:$number){
         reviewDecision
         reviews(first:100,after:$after){
           pageInfo{ hasNextPage endCursor }
           nodes{
             id state body submittedAt author{login} url
             reactionGroups{ content reactors{ totalCount } viewerHasReacted }
           }
         }
       }
     }
   }"
  "GraphQL query fetching a PR's submitted reviews and overall decision.
Kept separate from the conversation query rather than folded into it:
each connection carries its own cursor, and
`my-forge-ediff-review--query-all-pages' follows one.  Sharing the query
would mean either paging only one of the two connections or capping the
other, which is the silent truncation that paging exists to prevent.")

(defun my-forge-ediff-review--fetch-reviews ()
  "Fetch the PR's submitted reviews and redraw the conversation buffer.
Runs asynchronously; a failure leaves whatever was already shown."
  (let* ((s my-forge-ediff-review--session)
         (num (plist-get s :num)))
    (my-forge-ediff-review--query-all-pages
     my-forge-ediff-review--reviews-query
     `((owner . ,(plist-get s :owner))
       (repo . ,(plist-get s :repo))
       (number . ,num))
     '(repository pullRequest reviews)
     (lambda (nodes response)
       (my-forge-ediff-review--on-reviews-fetched nodes response num))
     "Could not fetch PR reviews")))

(defun my-forge-ediff-review--on-reviews-fetched (nodes response num)
  "Store review NODES from RESPONSE for PR NUM and redraw the buffer.
NUM guards against a request outliving its session, the same way the
conversation and thread fetches do."
  (when (and my-forge-ediff-review--session
             (equal num (plist-get my-forge-ediff-review--session :num)))
    (setf (plist-get my-forge-ediff-review--session :reviews)
          (my-forge-ediff-review-model-parse-review-nodes nodes))
    (setf (plist-get my-forge-ediff-review--session :review-decision)
          (my-forge-ediff-review-model-parse-review-decision response))
    (when (get-buffer my-forge-ediff-review--conversation-buffer-name)
      (my-forge-ediff-review--render-conversation))))

(defun my-forge-ediff-review--render-conversation ()
  "Fill the conversation buffer from the session and return it.
Does not display the buffer: an asynchronous refresh calls this too.
Point is preserved so that refresh does not pull a reader back to the
top of a discussion they are part-way through."
  (let ((s my-forge-ediff-review--session)
        (buf (get-buffer-create
              my-forge-ediff-review--conversation-buffer-name)))
    (with-current-buffer buf
      (unless my-forge-ediff-review--conversation-ready
        (when (fboundp 'markdown-mode)
          (markdown-mode))
        ;; Compose over the major mode rather than calling `local-set-key',
        ;; which would bind `g' in every markdown buffer by mutating the
        ;; keymap they all share.
        (use-local-map
         (make-composed-keymap my-forge-ediff-review-conversation-mode-map
                               (current-local-map)))
        (setq-local my-forge-ediff-review--conversation-ready t))
      (let ((inhibit-read-only t)
            (pos (point)))
        (erase-buffer)
        (insert (my-forge-ediff-review-model-format-conversation
                 (plist-get s :num)
                 (plist-get s :title)
                 (plist-get s :body)
                 (plist-get s :conversation)
                 (plist-get s :reviews)
                 (plist-get s :review-decision)))
        (goto-char (min pos (point-max))))
      (setq buffer-read-only t))
    buf))

(defcustom my-forge-ediff-review-conversation-pane-on-start t
  "When non-nil, open the conversation pane as soon as a review starts.
`D' toggles the pane during a review either way."
  :type 'boolean
  :group 'my-forge-ediff-review)

(defcustom my-forge-ediff-review-conversation-pane-height 0.25
  "Height of the conversation pane, as a fraction of the frame height."
  :type 'number
  :group 'my-forge-ediff-review)

(defun my-forge-ediff-review--show-conversation-pane ()
  "Display the conversation in a side window above the diff and return it.
The window is not selected, so focus stays where the reviewer was."
  (display-buffer-in-side-window
   (my-forge-ediff-review--render-conversation)
   `((side . top)
     (slot . 0)
     (window-height . ,my-forge-ediff-review-conversation-pane-height)
     (window-parameters . ((no-delete-other-windows . t))))))

(defun my-forge-ediff-review--show-conversation-on-start ()
  "Open the conversation pane when a review starts, if configured to."
  (when my-forge-ediff-review-conversation-pane-on-start
    (my-forge-ediff-review--show-conversation-pane)))

(defun my-forge-ediff-review-toggle-conversation ()
  "Show or hide the conversation pane above the diff.
Bound to `D' in the revision buffers and the sidebar.  Showing the pane
also refetches the conversation and reviews from GitHub."
  (interactive)
  (my-forge-ediff-review--ensure-session)
  (let ((window (get-buffer-window
                 my-forge-ediff-review--conversation-buffer-name)))
    (if (window-live-p window)
        (delete-window window)
      (my-forge-ediff-review--show-conversation-pane)
      (my-forge-ediff-review--fetch-conversation)
      (my-forge-ediff-review--fetch-reviews))))

(defun my-forge-ediff-review-show-conversation ()
  "Show the conversation pane, select it, and refetch it from GitHub.
Bound to `g' in the conversation buffer.  The pane opens at once with
the comments forge already cached locally and is refreshed in the
background."
  (interactive)
  (my-forge-ediff-review--ensure-session)
  (select-window (my-forge-ediff-review--show-conversation-pane))
  (my-forge-ediff-review--fetch-conversation)
  (my-forge-ediff-review--fetch-reviews))

(define-obsolete-function-alias 'my-forge-ediff-review-show-description
  #'my-forge-ediff-review-show-conversation "2026-08-07")

;;;; Existing review comments (fetched from GitHub)

(defconst my-forge-ediff-review--threads-query
  "query($owner:String!,$repo:String!,$number:Int!,$after:String){
     repository(owner:$owner,name:$repo){
       pullRequest(number:$number){
         reviewThreads(first:100,after:$after){
           pageInfo{ hasNextPage endCursor }
           nodes{
             id
             isResolved isOutdated path line originalLine originalStartLine
             diffSide
             comments(first:100){
               nodes{
                 databaseId body createdAt author{login} url
                 reactionGroups{ content reactors{ totalCount } viewerHasReacted }
               }
             }
           }
         }
       }
     }
   }"
  "GraphQL query fetching a PR's review threads and their inline comments.
The threads themselves are paged through by
`my-forge-ediff-review--query-all-pages'.  The comments *within* one
thread are still capped at 100: a single thread that long is
pathological, and paging each thread separately would cost one request
per thread on every refresh.")

(defun my-forge-ediff-review--fetch-existing-threads ()
  "Fetch the PR's existing review comments and overlay them when they arrive.
Runs asynchronously; failures are reported but never abort the review."
  (let* ((s my-forge-ediff-review--session)
         (num (plist-get s :num)))
    (my-forge-ediff-review--query-all-pages
     my-forge-ediff-review--threads-query
     `((owner . ,(plist-get s :owner))
       (repo . ,(plist-get s :repo))
       (number . ,num))
     '(repository pullRequest reviewThreads)
     (lambda (nodes _response)
       (my-forge-ediff-review--on-threads-fetched nodes num))
     "Could not fetch existing review comments")))

(defun my-forge-ediff-review--on-threads-fetched (nodes num)
  "Store thread NODES for PR NUM into the session and refresh overlays.
NUM guards the same way the conversation fetch does: a request that
outlives its session would otherwise hang one PR's inline comments on
another PR's files, at line numbers that mean nothing there."
  (when (and my-forge-ediff-review--session
             (equal num (plist-get my-forge-ediff-review--session :num)))
    (let ((entries (my-forge-ediff-review-model-parse-review-thread-nodes
                    nodes)))
      (setf (plist-get my-forge-ediff-review--session :existing) entries)
      (my-forge-ediff-review--refresh-all-buffers)
      (message "Loaded %d existing review comment(s)." (length entries)))))

(defun my-forge-ediff-review-open-at-github ()
  "Open the review thread at point at GitHub, or the PR page if there is none.
The escape hatch for everything this buffer cannot show: rendered
markdown, image diffs, and every action not implemented here.  Works
from the sidebar and the conversation buffer too, where there is no line
under point and the PR page is the right answer."
  (interactive)
  (my-forge-ediff-review--ensure-session)
  (let* ((s my-forge-ediff-review--session)
         (entry (my-forge-ediff-review--existing-at-point))
         (url (or (plist-get entry :url)
                  (my-forge-ediff-review-model-pullreq-url
                   (plist-get s :host)
                   (plist-get s :owner)
                   (plist-get s :repo)
                   (plist-get s :num)))))
    (message "Opening %s" url)
    (browse-url url)))

(defun my-forge-ediff-review-refresh ()
  "Refetch the PR's review threads and conversation from GitHub.
Bound to `g' wherever a review buffer takes keys.  Both fetches run
asynchronously and redraw what they touch as they land, so the sidebar
is redrawn immediately rather than waiting on the network."
  (interactive)
  (my-forge-ediff-review--ensure-session)
  (my-forge-ediff-review--fetch-existing-threads)
  (my-forge-ediff-review--fetch-conversation)
  (my-forge-ediff-review--fetch-reviews)
  (my-forge-ediff-review--refresh-sidebar)
  (message "Refreshing PR #%s from GitHub..."
           (plist-get my-forge-ediff-review--session :num)))

;;;; Overlays in ediff buffers

(defcustom my-forge-ediff-review-card-width 72
  "Inner content width, in columns, of an inline review comment card.
Bodies are word-wrapped to this width; the card grows wider only when a
header (author and timestamp) does not fit."
  :type 'integer
  :group 'my-forge-ediff-review)

(defface my-forge-ediff-review-diffstat-added-face
  '((t :inherit magit-diffstat-added))
  "Face for the added line count after a path in the review sidebar."
  :group 'my-forge-ediff-review)

(defface my-forge-ediff-review-diffstat-deleted-face
  '((t :inherit magit-diffstat-removed))
  "Face for the deleted line count after a path in the review sidebar."
  :group 'my-forge-ediff-review)

(defface my-forge-ediff-review-comment-face
  '((((background light)) :background "#fff8c5" :foreground "#24292f")
    (((background dark))  :background "#3a3a00" :foreground "#ffffff"))
  "Face for lines with pending review comments and inline body display."
  :group 'my-forge-ediff-review)

(defface my-forge-ediff-review-memo-face
  '((((background light)) :background "#ddf4ff" :foreground "#24292f")
    (((background dark))  :background "#002a3a" :foreground "#ffffff"))
  "Face for inline memos, which stay local and are never submitted."
  :group 'my-forge-ediff-review)

(defface my-forge-ediff-review-existing-comment-face
  '((((background light)) :background "#eaeef2" :foreground "#57606a")
    (((background dark))  :background "#21262d" :foreground "#8b949e"))
  "Face for existing review comments already posted to the PR on GitHub."
  :group 'my-forge-ediff-review)

(defface my-forge-ediff-review-outdated-comment-face
  '((((background light)) :background "#fff1e5" :foreground "#8a6d3b"
     :slant italic)
    (((background dark))  :background "#2d1a00" :foreground "#c9a227"
     :slant italic))
  "Face for review comments whose line no longer matches the current head.
Distinct from `my-forge-ediff-review-existing-comment-face' because the
card is sitting at a line number from an older commit: the text is worth
reading, its position is not worth trusting."
  :group 'my-forge-ediff-review)

(defcustom my-forge-ediff-review-dim-diff-faces t
  "When non-nil, soften ediff's diff highlight faces in review buffers.
Ediff's default `ediff-current-diff-*' and `ediff-fine-diff-*' faces
paint an opaque background and override the foreground, which hides the
buffer's own syntax highlighting.  While a review session is active
those faces are remapped, buffer-locally, to a background-only spec so
the font-lock foreground stays visible and code remains readable.  The
remap is scoped to the ediff revision buffers, so ediff used outside a
review keeps its normal, stronger highlighting."
  :type 'boolean
  :group 'my-forge-ediff-review)

(defconst my-forge-ediff-review--dim-diff-faces
  '((ediff-current-diff-A        . (:background "#3d2529"))
    (ediff-current-diff-B        . (:background "#1f3325"))
    (ediff-current-diff-C        . (:background "#2f2f1c"))
    (ediff-current-diff-Ancestor . (:background "#2f2f1c"))
    (ediff-fine-diff-A           . (:background "#5a2c33"))
    (ediff-fine-diff-B           . (:background "#2c4a35"))
    (ediff-fine-diff-C           . (:background "#4a4a24"))
    (ediff-fine-diff-Ancestor    . (:background "#4a4a24"))
    (ediff-even-diff-A           . (:background "#0f333d"))
    (ediff-even-diff-B           . (:background "#0f333d"))
    (ediff-even-diff-C           . (:background "#0f333d"))
    (ediff-even-diff-Ancestor    . (:background "#0f333d"))
    (ediff-odd-diff-A            . (:background "#0f333d"))
    (ediff-odd-diff-B            . (:background "#0f333d"))
    (ediff-odd-diff-C            . (:background "#0f333d"))
    (ediff-odd-diff-Ancestor     . (:background "#0f333d")))
  "Alist mapping ediff diff faces to their softened remap spec.
Each spec sets only a background, so the buffer's font-lock foreground —
its syntax highlighting — shows through the diff highlight.  Tuned for
the solarized-dark background used in this configuration.")

(defun my-forge-ediff-review--dim-diff-faces ()
  "Buffer-locally soften ediff's diff faces in the current revision buffer.
Uses `face-remap-set-base' so each face keeps only a subtle background,
which lets syntax highlighting remain visible underneath the diff
highlight.  No-op unless a review session is active and
`my-forge-ediff-review-dim-diff-faces' is non-nil."
  (when (and my-forge-ediff-review-dim-diff-faces
             my-forge-ediff-review--session)
    (dolist (pair my-forge-ediff-review--dim-diff-faces)
      (face-remap-set-base (car pair) (cdr pair)))))

(defun my-forge-ediff-review--side-for-rev (rev)
  "Return \"LEFT\" / \"RIGHT\" for REV in the current session, or nil."
  (let ((s my-forge-ediff-review--session))
    (cond
     ((equal rev (plist-get s :base-rev)) "LEFT")
     ((equal rev (plist-get s :head-rev)) "RIGHT"))))

(defun my-forge-ediff-review--put-overlay (buf line glyph header body face)
  "Show BODY as a boxed annotation card below LINE in BUF.
GLYPH marks the entry kind, HEADER titles the card (author + timestamp
for existing comments, or a kind label for comments and memos) and FACE
paints the whole card.  The source line is untouched: the card is an
overlay `after-string' on a zero-width overlay anchored at end-of-line,
so it never shifts `display-line-numbers-mode' or `nlinum-mode' counts.
When `my-forge-ediff-review--cards-collapsed' is non-nil the card is a
one-line summary instead of the full box."
  (with-current-buffer buf
    (save-excursion
      (goto-char (point-min))
      (forward-line (1- line))
      (let* ((eol (line-end-position))
             (ov (make-overlay eol eol nil t nil))
             (card (my-forge-ediff-review-model-format-card
                    glyph header body my-forge-ediff-review-card-width
                    my-forge-ediff-review--cards-collapsed)))
        (overlay-put ov 'my-forge-ediff-review t)
        (overlay-put ov 'priority 100)
        ;; Leave the leading newline unpropertized so no highlighted strip
        ;; bleeds to the window edge before the box; the card owns the face.
        (overlay-put ov 'after-string
                     (concat "\n" (propertize card 'face face)))))))

(defun my-forge-ediff-review--clear-overlays (&optional buf)
  "Remove all review overlays from BUF (defaults to current buffer)."
  (with-current-buffer (or buf (current-buffer))
    (remove-overlays (point-min) (point-max) 'my-forge-ediff-review t)))

(defun my-forge-ediff-review--reapply-overlays ()
  "Reapply comment and memo overlays in current buffer for its file/side."
  (when (and my-forge-ediff-review--session
             my-magit-ediff--buf-file
             my-magit-ediff--buf-rev)
    (my-forge-ediff-review--clear-overlays)
    (let* ((file my-magit-ediff--buf-file)
           (rev  my-magit-ediff--buf-rev)
           (side (my-forge-ediff-review--side-for-rev rev)))
      (when side
        (my-forge-ediff-review--put-existing-overlays
         (plist-get my-forge-ediff-review--session :existing) file side)
        (my-forge-ediff-review--put-side-overlays
         (plist-get my-forge-ediff-review--session :comments)
         file side "✎" "Comment" 'my-forge-ediff-review-comment-face)
        (my-forge-ediff-review--put-side-overlays
         (plist-get my-forge-ediff-review--session :memos)
         file side "▤" "Memo" 'my-forge-ediff-review-memo-face)))))

(defun my-forge-ediff-review--put-existing-overlays (entries file side)
  "Overlay existing review comments in ENTRIES matching FILE and SIDE.
Each card header carries the author, the comment's posting time and a
resolved marker so it is clearly distinguished from the reviewer's own
pending comments.

A thread GitHub reports as outdated is marked and painted differently.
Its line number counts positions in an older head, so the card lands
wherever that number falls in the current file -- which may be unrelated
code.  Saying so is the honest minimum; moving the card to where the
line went is a separate, much harder problem."
  (dolist (entry (my-forge-ediff-review-model-entries-for-side
                  entries file side))
    (let* ((author (or (plist-get entry :author) "reviewer"))
           (time (my-forge-ediff-review-model-format-time
                  (plist-get entry :created-at)))
           (resolved (if (plist-get entry :resolved) " (resolved)" ""))
           (outdated (plist-get entry :outdated))
           (header (concat author
                           (if (string-empty-p time) "" (concat "  " time))
                           resolved
                           (if outdated " (outdated)" ""))))
      (my-forge-ediff-review--put-overlay
       (current-buffer)
       (plist-get entry :line)
       "◈" header
       (my-forge-ediff-review-model-append-reactions
        (plist-get entry :body) (plist-get entry :reactions))
       (if outdated
           'my-forge-ediff-review-outdated-comment-face
         'my-forge-ediff-review-existing-comment-face)))))

(defun my-forge-ediff-review--put-side-overlays (entries file side glyph header face)
  "Overlay each of ENTRIES matching FILE and SIDE as a GLYPH/HEADER card.
FACE paints the card."
  (dolist (entry (my-forge-ediff-review-model-entries-for-side
                  entries file side))
    (my-forge-ediff-review--put-overlay
     (current-buffer)
     (plist-get entry :line)
     glyph header
     (plist-get entry :body)
     face)))

(defun my-forge-ediff-review--refresh-all-buffers ()
  "Reapply overlays in every revision buffer and redraw the sidebar."
  (dolist (buf my-magit-ediff--temp-buffers)
    (when (buffer-live-p buf)
      (with-current-buffer buf
        (my-forge-ediff-review--reapply-overlays))))
  (my-forge-ediff-review--refresh-sidebar))

(defun my-forge-ediff-review-toggle-cards ()
  "Fold or unfold every inline comment card in the review.
Folded cards shrink to a one-line summary so a diff dense with comments
stays readable; unfolding restores the full boxed body."
  (interactive)
  (setq my-forge-ediff-review--cards-collapsed
        (not my-forge-ediff-review--cards-collapsed))
  (my-forge-ediff-review--refresh-all-buffers)
  (message "Review comment cards %s"
           (if my-forge-ediff-review--cards-collapsed "folded" "unfolded")))

(defvar-local my-forge-ediff-review--keys-installed nil
  "Non-nil once review navigation keys are installed in this buffer.
Guards against `ediff-prepare-buffer-hook' firing more than once on the
same buffer and stacking composed keymaps on top of each other.")

(defun my-forge-ediff-review--setup-revision-keys ()
  "Install buffer-local keys for in-place ediff navigation and commenting.
Only active when a review session is running and the buffer has the
file/rev locals set by `my-magit-ediff--create-revision-buffer'."
  (when (and my-forge-ediff-review--session
             my-magit-ediff--buf-file
             my-magit-ediff--buf-rev
             (not my-forge-ediff-review--keys-installed))
    (let ((map (make-composed-keymap nil (current-local-map))))
      (define-key map (kbd "RET") #'my-forge-ediff-review-add-comment)
      (define-key map (kbd "m") #'my-forge-ediff-review-add-memo)
      (define-key map (kbd "r") #'my-forge-ediff-review-reply-to-comment)
      (define-key map (kbd "R") #'my-forge-ediff-review-toggle-resolved)
      (define-key map (kbd "d") #'my-forge-ediff-review-toggle-reviewed)
      (define-key map (kbd "D") #'my-forge-ediff-review-toggle-conversation)
      (define-key map (kbd "c") #'my-forge-ediff-review-toggle-cards)
      (define-key map (kbd "g") #'my-forge-ediff-review-refresh)
      (define-key map (kbd "o") #'my-forge-ediff-review-open-at-github)
      (define-key map (kbd "n") #'my-forge-ediff-review-next-diff)
      (define-key map (kbd "p") #'my-forge-ediff-review-prev-diff)
      (define-key map (kbd "]") #'my-forge-ediff-review-next-annotation)
      (define-key map (kbd "[") #'my-forge-ediff-review-prev-annotation)
      (define-key map (kbd "q") #'my-forge-ediff-review-quit-ediff)
      (use-local-map map)
      (setq-local my-forge-ediff-review--keys-installed t))))

(defun my-forge-ediff-review--prepare-buffer ()
  "Apply overlays and install nav/comment keys in the current revision buffer."
  (my-forge-ediff-review--reapply-overlays)
  (my-forge-ediff-review--setup-revision-keys)
  (my-forge-ediff-review--dim-diff-faces)
  (my-forge-ediff-review--refresh-sidebar))

;; Hook so that comments persist and review keys exist when ediff
;; (re)visits a file.
(add-hook 'ediff-prepare-buffer-hook
          #'my-forge-ediff-review--prepare-buffer)

;;;; Context detection

(defun my-forge-ediff-review--current-context ()
  "Return plist (:path :line :side) for point in current buffer, or nil.
Side is \"LEFT\" when the buffer shows the PR base commit, \"RIGHT\"
when it shows the head."
  (when my-forge-ediff-review--session
    (let ((file my-magit-ediff--buf-file)
          (rev  my-magit-ediff--buf-rev)
          (line (line-number-at-pos)))
      (when (and file rev)
        (let* ((s my-forge-ediff-review--session)
               (side (cond
                      ((equal rev (plist-get s :base-rev)) "LEFT")
                      ((equal rev (plist-get s :head-rev)) "RIGHT"))))
          (when side
            (list :path file :line line :side side)))))))

;;;; Moving between annotated lines

(defun my-forge-ediff-review--annotated-lines ()
  "Return the sorted lines carrying any review annotation in this buffer.
Derived from the session rather than by scanning overlays: an overlay
carries only a flag saying it belongs to the review, so it cannot say
which line it annotates once found, and a collapsed card looks no
different from an expanded one to a scan."
  (let ((ctx (my-forge-ediff-review--current-context))
        (s my-forge-ediff-review--session))
    (when ctx
      (my-forge-ediff-review-model-annotated-lines
       (append (plist-get s :existing)
               (plist-get s :comments)
               (plist-get s :memos))
       (plist-get ctx :path)
       (plist-get ctx :side)))))

(defun my-forge-ediff-review--goto-annotated-line (direction)
  "Move point to the next annotated line in DIRECTION, `next\=' or `prev\='.
Reports the position within the file so a wrap around the end is
obvious rather than silently disorienting."
  (my-forge-ediff-review--ensure-session)
  (let ((lines (my-forge-ediff-review--annotated-lines)))
    (unless lines
      (user-error "No review comments or memos in this file"))
    (let* ((current (line-number-at-pos))
           (target (if (eq direction 'next)
                       (my-forge-ediff-review-model-line-after lines current)
                     (my-forge-ediff-review-model-line-before lines current)))
           (wrapped (if (eq direction 'next)
                        (<= target current)
                      (>= target current))))
      (goto-char (point-min))
      (forward-line (1- target))
      (message "Review annotation %d/%d%s"
               (1+ (seq-position lines target))
               (length lines)
               (if wrapped " (wrapped)" "")))))

(defun my-forge-ediff-review-next-annotation ()
  "Move point to the next line carrying a review comment, memo or thread."
  (interactive)
  (my-forge-ediff-review--goto-annotated-line 'next))

(defun my-forge-ediff-review-prev-annotation ()
  "Move point to the previous line carrying a review comment, memo or thread."
  (interactive)
  (my-forge-ediff-review--goto-annotated-line 'prev))

;;;; Adding comments and memos

;; Comments and memos share one markdown editor and behave the same way:
;; a line carries at most one entry of each kind, reopening the editor
;; prefills the existing body for in-place editing, and saving it empty
;; removes it.  They differ only in which session list they land in
;; (:comments is submitted to GitHub, :memos stays local).
(defconst my-forge-ediff-review--kinds
  '((comment . (:key :comments :label "Comment"))
    (memo    . (:key :memos    :label "Memo")))
  "Per-kind metadata: session plist key and human label.")

(defvar my-forge-ediff-review--editor-ctx nil
  "Buffer-local context plist while editing a comment or memo.")

(defvar my-forge-ediff-review--editor-kind nil
  "Buffer-local kind symbol (`comment' or `memo') of the active editor.")

(defun my-forge-ediff-review--kind-key (kind)
  "Return the session plist key storing entries of KIND."
  (plist-get (alist-get kind my-forge-ediff-review--kinds) :key))

(defun my-forge-ediff-review--kind-label (kind)
  "Return the human-readable label for KIND."
  (plist-get (alist-get kind my-forge-ediff-review--kinds) :label))

(defun my-forge-ediff-review-add-comment ()
  "Add a PR review comment for the line at point in this ediff buffer.
Reopening the editor on the same line prefills the existing comment for
in-place editing; saving it empty removes it."
  (interactive)
  (my-forge-ediff-review--start-editor 'comment))

(defun my-forge-ediff-review-add-memo ()
  "Attach a local memo to the line at point.
Memos are never submitted to GitHub.  Editing the line again reopens the
existing memo; saving it empty removes it."
  (interactive)
  (my-forge-ediff-review--start-editor 'memo))

(defun my-forge-ediff-review--start-editor (kind)
  "Open the editor of KIND for the current line, validating context first."
  (my-forge-ediff-review--ensure-session)
  (let ((ctx (my-forge-ediff-review--current-context)))
    (unless ctx
      (user-error
       "Not in a review ediff revision buffer (no file/rev context)"))
    (my-forge-ediff-review--open-editor ctx kind)))

(defun my-forge-ediff-review--existing-entry-body (ctx kind)
  "Return the body of an existing entry of KIND at CTX, or nil."
  (let ((entry (my-forge-ediff-review-model-find-entry
                (plist-get my-forge-ediff-review--session
                           (my-forge-ediff-review--kind-key kind))
                (plist-get ctx :path)
                (plist-get ctx :line)
                (plist-get ctx :side))))
    (and entry (plist-get entry :body))))

(defun my-forge-ediff-review--open-editor (ctx kind)
  "Pop up a markdown editor for an entry of KIND described by CTX."
  (let ((buf (generate-new-buffer
              (format "*forge-review-%s*" kind)))
        (prefill (my-forge-ediff-review--existing-entry-body ctx kind)))
    (with-current-buffer buf
      (when (fboundp 'markdown-mode)
        (markdown-mode))
      (insert (format
               "<!-- %s for %s:%d (%s) — C-c C-c to save, C-c C-k to cancel. \
HTML comments are stripped. -->\n\n"
               (my-forge-ediff-review--kind-label kind)
               (plist-get ctx :path)
               (plist-get ctx :line)
               (plist-get ctx :side)))
      (when prefill
        (insert prefill))
      (setq-local my-forge-ediff-review--editor-ctx ctx)
      (setq-local my-forge-ediff-review--editor-kind kind)
      (local-set-key (kbd "C-c C-c") #'my-forge-ediff-review--save-entry)
      (local-set-key (kbd "C-c C-k") #'my-forge-ediff-review--cancel-entry)
      (goto-char (point-max)))
    (pop-to-buffer buf)))

(defun my-forge-ediff-review--strip-html-comments (text)
  "Remove `<!-- ... -->' blocks from TEXT."
  (replace-regexp-in-string "<!--\\(.\\|\n\\)*?-->" "" text))

(defun my-forge-ediff-review--save-entry ()
  "Finalize the comment/memo in the current editor buffer and store it."
  (interactive)
  (let* ((ctx my-forge-ediff-review--editor-ctx)
         (kind my-forge-ediff-review--editor-kind)
         (body (string-trim
                (my-forge-ediff-review--strip-html-comments
                 (buffer-string)))))
    (unless my-forge-ediff-review--session
      (user-error "Review session disappeared; not saving"))
    (my-forge-ediff-review--store-entry ctx kind body)
    (let ((buf (current-buffer)))
      (quit-window)
      (kill-buffer buf))
    (my-forge-ediff-review--refresh-all-buffers)
    (message "%s saved (%d pending)."
             (my-forge-ediff-review--kind-label kind)
             (length (plist-get my-forge-ediff-review--session
                                (my-forge-ediff-review--kind-key kind))))))

(defun my-forge-ediff-review--store-entry (ctx kind body)
  "Store an entry of KIND with BODY at CTX into the session.
An entry replaces any existing entry of the same KIND on the same line
and side; an empty BODY removes it."
  (let* ((key (my-forge-ediff-review--kind-key kind))
         (entries (plist-get my-forge-ediff-review--session key))
         (existing (my-forge-ediff-review-model-find-entry
                    entries (plist-get ctx :path)
                    (plist-get ctx :line) (plist-get ctx :side))))
    (when existing
      (setq entries (my-forge-ediff-review-model-remove-entry
                     entries existing)))
    (setf (plist-get my-forge-ediff-review--session key)
          (if (string-empty-p body)
              entries
            (cons (append ctx (list :body body)) entries)))))

(defun my-forge-ediff-review--cancel-entry ()
  "Discard the in-progress comment/memo editor."
  (interactive)
  (let ((buf (current-buffer)))
    (quit-window)
    (kill-buffer buf))
  (message "Editing cancelled."))

;;;; Replying to existing review threads

(defvar my-forge-ediff-review--reply-target nil
  "Buffer-local entry plist of the existing comment being replied to.")

(defun my-forge-ediff-review--existing-at-point ()
  "Return the first existing review comment entry on the line at point, or nil."
  (let ((ctx (my-forge-ediff-review--current-context)))
    (and ctx
         (my-forge-ediff-review-model-find-entry
          (plist-get my-forge-ediff-review--session :existing)
          (plist-get ctx :path)
          (plist-get ctx :line)
          (plist-get ctx :side)))))

(defun my-forge-ediff-review-reply-to-comment ()
  "Reply to the existing review thread on the line at point.
The reply is posted immediately to GitHub; it is not part of the batch
of pending comments collected for a new review."
  (interactive)
  (my-forge-ediff-review--ensure-session)
  (let ((entry (my-forge-ediff-review--existing-at-point)))
    (unless entry
      (user-error "No existing review comment on this line to reply to"))
    (unless (plist-get entry :reply-to-id)
      (user-error "This review comment cannot be replied to (no comment id)"))
    (my-forge-ediff-review--open-reply-editor entry)))

(defun my-forge-ediff-review--open-reply-editor (entry)
  "Pop up a markdown editor to reply to the thread described by ENTRY."
  (let ((buf (generate-new-buffer "*forge-review-reply*")))
    (with-current-buffer buf
      (when (fboundp 'markdown-mode)
        (markdown-mode))
      (insert (format
               "<!-- Reply to %s at %s:%d (%s) — C-c C-c to send, \
C-c C-k to cancel.  HTML comments are stripped. -->\n\n"
               (or (plist-get entry :author) "reviewer")
               (plist-get entry :path)
               (plist-get entry :line)
               (plist-get entry :side)))
      (setq-local my-forge-ediff-review--reply-target entry)
      (local-set-key (kbd "C-c C-c") #'my-forge-ediff-review--send-reply)
      (local-set-key (kbd "C-c C-k") #'my-forge-ediff-review--cancel-entry)
      (goto-char (point-max)))
    (pop-to-buffer buf)))

(defun my-forge-ediff-review--send-reply ()
  "POST the reply in the current editor buffer, then refresh existing threads."
  (interactive)
  (my-forge-ediff-review--ensure-session)
  (let* ((entry my-forge-ediff-review--reply-target)
         (reply-to-id (plist-get entry :reply-to-id))
         (body (string-trim
                (my-forge-ediff-review--strip-html-comments
                 (buffer-string))))
         (s my-forge-ediff-review--session))
    (when (string-empty-p body)
      (user-error "Reply body is empty"))
    (ghub-post
     (format "/repos/%s/%s/pulls/%s/comments/%s/replies"
             (plist-get s :owner) (plist-get s :repo)
             (plist-get s :num) reply-to-id)
     `((body . ,body))
     :auth 'forge
     :host (plist-get s :host)
     :callback (lambda (_value &rest _)
                 (message "Reply sent.")
                 (my-forge-ediff-review--fetch-existing-threads))
     :errorback (lambda (err &rest _)
                  (message "Reply failed: %S" err)))
    (let ((buf (current-buffer)))
      (quit-window)
      (kill-buffer buf))))

;;;; Resolving / unresolving review threads

(defconst my-forge-ediff-review--resolve-mutation
  "mutation($threadId:ID!){
     resolveReviewThread(input:{threadId:$threadId}){ thread{ id isResolved } }
   }"
  "GraphQL mutation marking a review thread resolved.")

(defconst my-forge-ediff-review--unresolve-mutation
  "mutation($threadId:ID!){
     unresolveReviewThread(input:{threadId:$threadId}){ thread{ id isResolved } }
   }"
  "GraphQL mutation marking a review thread unresolved.")

(defun my-forge-ediff-review-toggle-resolved ()
  "Resolve or unresolve the existing review thread on the line at point."
  (interactive)
  (my-forge-ediff-review--ensure-session)
  (let ((entry (my-forge-ediff-review--existing-at-point)))
    (unless entry
      (user-error "No existing review comment on this line"))
    (let ((thread-id (plist-get entry :thread-id)))
      (unless thread-id
        (user-error "This review comment has no thread id to resolve"))
      (my-forge-ediff-review--set-thread-resolved
       thread-id (not (plist-get entry :resolved))))))

(defun my-forge-ediff-review--set-thread-resolved (thread-id resolve)
  "Mark THREAD-ID resolved when RESOLVE is non-nil, else unresolved.
Refreshes the inline overlays once GitHub confirms the change."
  (let ((s my-forge-ediff-review--session))
    (ghub-query
      (if resolve
          my-forge-ediff-review--resolve-mutation
        my-forge-ediff-review--unresolve-mutation)
      `((threadId . ,thread-id))
      :auth 'forge
      :host (plist-get s :host)
      :callback (lambda (_value &rest _)
                  (message "Thread %s." (if resolve "resolved" "unresolved"))
                  (my-forge-ediff-review--fetch-existing-threads))
      :errorback (lambda (err &rest _)
                   (message "Could not update thread: %S" err)))))

;;;; Listing / discarding

(defun my-forge-ediff-review-list-comments ()
  "Show pending review comments in a dedicated buffer."
  (interactive)
  (my-forge-ediff-review--ensure-session)
  (let* ((comments (reverse
                    (plist-get my-forge-ediff-review--session :comments)))
         (buf (get-buffer-create "*forge-review-pending*")))
    (with-current-buffer buf
      (let ((inhibit-read-only t))
        (erase-buffer)
        (if (null comments)
            (insert "No pending comments.\n")
          (let ((i 0))
            (dolist (c comments)
              (setq i (1+ i))
              (insert (format "[%d] %s:%d (%s)\n%s\n\n"
                              i
                              (plist-get c :path)
                              (plist-get c :line)
                              (plist-get c :side)
                              (plist-get c :body))))))
        (insert
         (format "\n-- PR #%s — d <n> discard, s submit --\n"
                 (plist-get my-forge-ediff-review--session :num))))
      (special-mode)
      (local-set-key "d" #'my-forge-ediff-review-discard-comment)
      (local-set-key "s" #'my-forge-ediff-review-submit)
      (local-set-key "g" #'my-forge-ediff-review-list-comments))
    (pop-to-buffer buf)))

(defun my-forge-ediff-review-discard-comment (n)
  "Discard pending comment number N (1-based, as shown in the list)."
  (interactive "nDiscard comment #: ")
  (my-forge-ediff-review--ensure-session)
  (let* ((comments (reverse
                    (plist-get my-forge-ediff-review--session :comments)))
         (len (length comments)))
    (unless (and (>= n 1) (<= n len))
      (user-error "Out of range (1..%d)" len))
    (let* ((target (nth (1- n) comments))
           (remaining (cl-remove target comments :count 1 :test #'eq)))
      (setf (plist-get my-forge-ediff-review--session :comments)
            (reverse remaining)))
    (my-forge-ediff-review--refresh-all-buffers)
    (message "Discarded comment #%d. %d pending." n
             (length (plist-get my-forge-ediff-review--session :comments)))
    (when (get-buffer "*forge-review-pending*")
      (my-forge-ediff-review-list-comments))))

;;;; Submit

(defun my-forge-ediff-review--build-payload (event summary)
  "Build the JSON payload for a PR review POST."
  (let* ((s my-forge-ediff-review--session)
         (comments (reverse (plist-get s :comments))))
    `((commit_id . ,(plist-get s :head-rev))
      (event    . ,event)
      (body     . ,(or summary ""))
      (comments . ,(my-forge-ediff-review-model-payload-comments comments)))))

(defvar my-forge-ediff-review--summary-event nil
  "Buffer-local: the event chosen for the summary editor.")

(defun my-forge-ediff-review-submit ()
  "Pick a review event then open a buffer to write the summary in.
The actual POST happens when the user types `C-c C-c' in that buffer."
  (interactive)
  (my-forge-ediff-review--ensure-session)
  (let ((event (completing-read
                "Event: " '("COMMENT" "APPROVE" "REQUEST_CHANGES")
                nil t nil nil "COMMENT")))
    (my-forge-ediff-review--open-summary-editor event)))

(defun my-forge-ediff-review--open-summary-editor (event)
  "Pop up a markdown buffer for the top-level review summary."
  (let ((buf (generate-new-buffer "*forge-review-summary*"))
        (pr-num (plist-get my-forge-ediff-review--session :num))
        (pending (length
                  (plist-get my-forge-ediff-review--session :comments))))
    (with-current-buffer buf
      (when (fboundp 'markdown-mode)
        (markdown-mode))
      (insert (format
               "<!-- Review for PR #%s — event: %s — %d inline comment(s).\n\
C-c C-c submits, C-c C-k cancels. HTML comments are stripped. -->\n\n"
               pr-num event pending))
      (setq-local my-forge-ediff-review--summary-event event)
      (local-set-key (kbd "C-c C-c")
                     #'my-forge-ediff-review--submit-from-editor)
      (local-set-key (kbd "C-c C-k")
                     #'my-forge-ediff-review--cancel-summary)
      (goto-char (point-max)))
    (pop-to-buffer buf)))

(defun my-forge-ediff-review--submit-from-editor ()
  "Finalize the summary in the current editor buffer and POST the review."
  (interactive)
  (my-forge-ediff-review--ensure-session)
  (let* ((event my-forge-ediff-review--summary-event)
         (raw (buffer-string))
         (summary (string-trim
                   (my-forge-ediff-review--strip-html-comments raw)))
         (comments (plist-get my-forge-ediff-review--session :comments)))
    (unless event
      (user-error "No event recorded for this summary buffer"))
    (when (and (string= event "COMMENT")
               (null comments)
               (string-empty-p summary))
      (user-error "Nothing to submit"))
    (my-forge-ediff-review--do-submit event summary)
    (let ((buf (current-buffer)))
      (quit-window)
      (kill-buffer buf))))

(defun my-forge-ediff-review--cancel-summary ()
  "Discard the summary editor without submitting."
  (interactive)
  (let ((buf (current-buffer)))
    (quit-window)
    (kill-buffer buf))
  (message "Submission cancelled."))

(defun my-forge-ediff-review--do-submit (event summary)
  "POST EVENT/SUMMARY plus the session's pending inline comments via ghub."
  (let* ((s my-forge-ediff-review--session)
         (comment-count (length (plist-get s :comments))))
    (ghub-post
     (format "/repos/%s/%s/pulls/%s/reviews"
             (plist-get s :owner)
             (plist-get s :repo)
             (plist-get s :num))
     (my-forge-ediff-review--build-payload event summary)
     :auth 'forge
     :host (plist-get s :host)
     :callback (lambda (_value &rest _)
                 (message "Review submitted: %s (%d comments)"
                          event comment-count)
                 (setf (plist-get my-forge-ediff-review--session :comments)
                       nil)
                 (my-forge-ediff-review--refresh-all-buffers)
                 (when (get-buffer "*forge-review-pending*")
                   (my-forge-ediff-review-list-comments)))
     :errorback (lambda (err &rest _)
                  (message "Review submission failed: %S" err)))))

;;;; Reviewed flag

(defun my-forge-ediff-review--toggle-reviewed-path (path)
  "Toggle the reviewed flag for PATH and redraw the sidebar."
  (my-forge-ediff-review--ensure-session)
  (setf (plist-get my-forge-ediff-review--session :reviewed)
        (my-forge-ediff-review-model-toggle-reviewed
         (plist-get my-forge-ediff-review--session :reviewed) path))
  (my-forge-ediff-review--refresh-sidebar)
  (message "%s marked %s." path
           (if (my-forge-ediff-review-model-reviewed-p
                (plist-get my-forge-ediff-review--session :reviewed) path)
               "reviewed" "not reviewed")))

(defun my-forge-ediff-review-toggle-reviewed ()
  "Toggle the reviewed flag for the file in the current revision buffer."
  (interactive)
  (my-forge-ediff-review--ensure-session)
  (let ((path my-magit-ediff--buf-file))
    (unless path
      (user-error "Not in a review ediff revision buffer"))
    (my-forge-ediff-review--toggle-reviewed-path path)))

;;;; File-list sidebar

(defconst my-forge-ediff-review--sidebar-name "*forge-review-files*"
  "Name of the buffer hosting the GitHub-style file-list sidebar.")

(defvar my-forge-ediff-review-sidebar-mode-map
  (let ((map (make-sparse-keymap)))
    (define-key map (kbd "RET") #'my-forge-ediff-review-sidebar-open)
    (define-key map (kbd "<mouse-1>") #'my-forge-ediff-review-sidebar-open)
    (define-key map (kbd "d") #'my-forge-ediff-review-sidebar-toggle-reviewed)
    (define-key map (kbd "SPC") #'my-forge-ediff-review-sidebar-toggle-reviewed)
    (define-key map (kbd "D") #'my-forge-ediff-review-toggle-conversation)
    (define-key map (kbd "g") #'my-forge-ediff-review-refresh)
    (define-key map (kbd "o") #'my-forge-ediff-review-open-at-github)
    (define-key map (kbd "n") #'next-line)
    (define-key map (kbd "p") #'previous-line)
    (define-key map (kbd "q") #'my-forge-ediff-review-sidebar-quit)
    map)
  "Keymap for `my-forge-ediff-review-sidebar-mode'.")

(define-derived-mode my-forge-ediff-review-sidebar-mode special-mode
  "ReviewFiles"
  "Major mode for the forge ediff review file-list sidebar."
  (setq truncate-lines t))

(defun my-forge-ediff-review--file-counts (path)
  "Return (COMMENTS MEMOS THREADS UNRESOLVED) counts for PATH.
COMMENTS and MEMOS are the reviewer\='s own pending entries; THREADS and
UNRESOLVED describe the discussion already on GitHub, counted per thread
so one long back-and-forth does not read as many separate ones."
  (let ((threads (my-forge-ediff-review-model-count-threads-for-file
                  (plist-get my-forge-ediff-review--session :existing) path)))
    (list (my-forge-ediff-review-model-count-for-file
           (plist-get my-forge-ediff-review--session :comments) path)
          (my-forge-ediff-review-model-count-for-file
           (plist-get my-forge-ediff-review--session :memos) path)
          (car threads)
          (cdr threads))))

(defun my-forge-ediff-review--insert-sidebar-file (file current-p reviewed-p)
  "Insert one sidebar line for FILE carrying its path as a text property.
CURRENT-P highlights the file open in ediff; REVIEWED-P picks the box."
  (let* ((counts (my-forge-ediff-review--file-counts file))
         (diffstat (alist-get file (plist-get my-forge-ediff-review--session
                                              :diffstat)
                              nil nil #'equal))
         (text (apply #'my-forge-ediff-review-model-format-file-line
                      file current-p reviewed-p
                      (append counts (list diffstat))))
         (start (point)))
    (insert text "\n")
    (put-text-property start (point) 'my-forge-ediff-review-file file)
    (when current-p
      (put-text-property start (point) 'face 'highlight))))

(defun my-forge-ediff-review--insert-sidebar-commit (commit)
  "Insert one sidebar line for COMMIT carrying its hash as a text property.
COMMIT is a plist (:hash :subject) from
`my-forge-ediff-review--pr-commits'.  The hash property lets RET show
the commit via `magit-show-commit'."
  (let ((start (point)))
    (insert (my-forge-ediff-review-model-format-commit-line
             (plist-get commit :hash) (plist-get commit :subject))
            "\n")
    (put-text-property start (point) 'my-forge-ediff-review-commit
                       (plist-get commit :hash))
    (put-text-property start (point) 'face 'shadow)))

(defun my-forge-ediff-review--insert-sidebar-commits ()
  "Insert the session's commit history section into the sidebar.
Nothing is inserted when the session carries no commits, so the sidebar
looks unchanged for a PR whose range is empty."
  (let ((commits (plist-get my-forge-ediff-review--session :commits)))
    (when commits
      (insert (propertize (format "\nCommits (%d)\n" (length commits))
                          'face 'bold))
      (dolist (commit commits)
        (my-forge-ediff-review--insert-sidebar-commit commit)))))

(defun my-forge-ediff-review--render-sidebar ()
  "Rebuild the sidebar buffer from session and engine state."
  (let ((buffer (get-buffer-create my-forge-ediff-review--sidebar-name))
        (reviewed (plist-get my-forge-ediff-review--session :reviewed))
        (current my-magit-ediff--current-index))
    (with-current-buffer buffer
      (unless (derived-mode-p 'my-forge-ediff-review-sidebar-mode)
        (my-forge-ediff-review-sidebar-mode))
      (let ((saved-line (line-number-at-pos))
            (inhibit-read-only t)
            (index 0))
        (erase-buffer)
        (insert (propertize
                 (format "PR #%s  reviewed %d/%d\n"
                         (plist-get my-forge-ediff-review--session :num)
                         (length reviewed)
                         (length my-magit-ediff--files))
                 'face 'bold))
        (let ((title (plist-get my-forge-ediff-review--session :title)))
          (when (and title (not (string-empty-p title)))
            ;; One line; the sidebar's `truncate-lines' clips a long title
            ;; at the window edge, which is fine here.
            (insert (propertize title 'face 'bold) "\n")))
        (insert (propertize "D: toggle conversation\n\n" 'face 'shadow))
        (dolist (file my-magit-ediff--files)
          (my-forge-ediff-review--insert-sidebar-file
           file (= index current)
           (my-forge-ediff-review-model-reviewed-p reviewed file))
          (setq index (1+ index)))
        (my-forge-ediff-review--insert-sidebar-commits)
        (goto-char (point-min))
        (forward-line (1- saved-line))))))

(defun my-forge-ediff-review--show-sidebar ()
  "Display the file-list sidebar in a persistent left side window.
The `no-delete-other-windows' parameter keeps it alive across ediff's
own window reconfiguration."
  (my-forge-ediff-review--render-sidebar)
  (display-buffer-in-side-window
   (get-buffer my-forge-ediff-review--sidebar-name)
   '((side . left)
     (slot . 0)
     (window-width . 38)
     (window-parameters . ((no-delete-other-windows . t))))))

(defun my-forge-ediff-review--refresh-sidebar ()
  "Redraw the sidebar when it exists."
  (let ((buffer (get-buffer my-forge-ediff-review--sidebar-name)))
    (when (buffer-live-p buffer)
      (my-forge-ediff-review--render-sidebar))))

(defun my-forge-ediff-review--sidebar-file-at-point ()
  "Return the file on the current sidebar line or signal an error."
  (or (get-text-property (point) 'my-forge-ediff-review-file)
      (user-error "No file on this line")))

(defun my-forge-ediff-review-sidebar-open ()
  "Open the entry on the current sidebar line.
A file line starts (or jumps to) its ediff; a commit line shows the
commit in a `magit-show-commit' buffer."
  (interactive)
  (let ((commit (get-text-property (point) 'my-forge-ediff-review-commit)))
    (if commit
        (magit-show-commit commit)
      (let* ((file (my-forge-ediff-review--sidebar-file-at-point))
             (index (seq-position my-magit-ediff--files file #'string=)))
        (when index
          (my-magit-ediff-goto-index index))))))

(defun my-forge-ediff-review-sidebar-toggle-reviewed ()
  "Toggle the reviewed flag for the file on the current sidebar line."
  (interactive)
  (my-forge-ediff-review--toggle-reviewed-path
   (my-forge-ediff-review--sidebar-file-at-point)))

(defun my-forge-ediff-review-sidebar-quit ()
  "End the review session.  Quit the open diff first if one is shown."
  (interactive)
  (let ((control my-magit-ediff--control-buffer))
    (if (and control (buffer-live-p control))
        (message "Quit the current diff first (press q in it), then q here.")
      (my-magit-ediff--cleanup)
      (message "Review ended."))))

;;;; Lifecycle wiring between the engine and the sidebar

(defun my-forge-ediff-review--navigation ()
  "Keep the sidebar in control after a file is quit, instead of prompting."
  (my-forge-ediff-review--render-sidebar)
  (let ((window (get-buffer-window my-forge-ediff-review--sidebar-name)))
    (when (window-live-p window)
      (select-window window))))

(defun my-forge-ediff-review--kill-buffer-and-window (name)
  "Delete the window showing the buffer called NAME, then kill the buffer."
  (let ((buffer (get-buffer name)))
    (when (buffer-live-p buffer)
      (let ((window (get-buffer-window buffer)))
        (when (window-live-p window)
          (ignore-errors (delete-window window))))
      (kill-buffer buffer))))

(defun my-forge-ediff-review--on-cleanup ()
  "Tear down the side windows and review session when the engine cleans up."
  (my-forge-ediff-review--kill-buffer-and-window
   my-forge-ediff-review--sidebar-name)
  (my-forge-ediff-review--kill-buffer-and-window
   my-forge-ediff-review--conversation-buffer-name)
  (setq my-magit-ediff-navigation-function
        #'my-magit-ediff--prompt-navigation)
  (remove-hook 'my-magit-ediff-start-hook
               #'my-forge-ediff-review--show-sidebar)
  (remove-hook 'my-magit-ediff-start-hook
               #'my-forge-ediff-review--show-conversation-on-start)
  (remove-hook 'my-magit-ediff-cleanup-hook
               #'my-forge-ediff-review--on-cleanup)
  (setq my-forge-ediff-review--session nil))

(defun my-forge-ediff-review--install-sidebar-hooks ()
  "Route engine navigation and cleanup through the review sidebar."
  (setq my-magit-ediff-navigation-function
        #'my-forge-ediff-review--navigation)
  (add-hook 'my-magit-ediff-start-hook
            #'my-forge-ediff-review--show-sidebar)
  (add-hook 'my-magit-ediff-start-hook
            #'my-forge-ediff-review--show-conversation-on-start)
  (add-hook 'my-magit-ediff-cleanup-hook
            #'my-forge-ediff-review--on-cleanup))

(provide 'my-forge-ediff-review)
;;; my-forge-ediff-review.el ends here
