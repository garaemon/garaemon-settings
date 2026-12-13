;;; my-ollama-rewrite.el --- Proofread or translate the region with Ollama -*- lexical-binding: t; -*-

;;; Commentary:
;; Two commands send the region to the local Ollama server and stream the
;; answer into a result buffer below the source:
;;
;; - `my-ollama-rewrite-proofread' improves English text.
;; - `my-ollama-rewrite-translate' translates between English and Japanese,
;;   into English for mostly Japanese text and into Japanese otherwise.
;;
;; In the result buffer, RET replaces the region with the answer, w copies the
;; answer, g asks again, and q closes the buffer.  The prompts follow the AI
;; commands of the Something app (https://github.com/garaemon/Something).

;;; Code:

(require 'cl-lib)
(require 'my-ollama)

(defvar gptel-backend)
(defvar gptel-model)
(defvar gptel-use-tools)
(defvar gptel-use-context)
(defvar gptel--request-params)
(declare-function gptel-request "gptel-request")
(declare-function gptel-abort "gptel-request")

(defcustom my-ollama-rewrite-model my-ollama-chat-model
  "Ollama model that proofreads and translates the region."
  :type 'string
  :group 'my-ollama)

(cl-defstruct (my-ollama-rewrite-command
               (:constructor my-ollama-rewrite-make-command))
  "A rewrite that the model applies to the region."
  (title "" :type string :documentation "Heading of the result buffer.")
  (prompt-template
   "" :type string
   :documentation "Prompt with {text} for the region and {targetLanguage}."))

(defconst my-ollama-rewrite-proofread-command
  (my-ollama-rewrite-make-command
   :title "Proofread English"
   :prompt-template
   "You are an editor of English text. Improve the text between the <text> \
tags: fix grammar, spelling, and punctuation, and make awkward wording natural \
and clear. Keep the meaning, the tone, and the formatting, such as line breaks, \
lists, and Markdown.
Answer with only the improved text: no explanation, no quotes, no tags, and no \
preface.

<text>
{text}
</text>"))

(defconst my-ollama-rewrite-translate-command
  (my-ollama-rewrite-make-command
   :title "Translate"
   :prompt-template
   "You are a translator between English and Japanese. Translate the text \
between the <text> tags into {targetLanguage}. Keep the meaning, the tone, and \
the formatting, such as line breaks, lists, and Markdown.
Answer with only the translation: no explanation, no quotes, no tags, and no \
preface.

<text>
{text}
</text>"))

(defconst my-ollama-rewrite-result-buffer-name "*ollama-rewrite*"
  "Buffer that shows the region and the answer of the model.")

(defvar my-ollama-rewrite-request-function #'my-ollama-rewrite-request-with-gptel
  "Function that sends a prompt to the model and streams the answer.
It receives PROMPT, ON-CHUNK, ON-DONE and ON-ERROR.  It calls ON-CHUNK with
each piece of the answer, then ON-DONE with no argument, or ON-ERROR with a
message.  The result buffer is current during the call.  Tests replace this to
drop the server.")

(defconst my-ollama-rewrite--japanese-character-weight 3
  "Number of letters of another script that one kana or kanji counts as.
A Japanese word takes fewer characters than its English translation, so an
unweighted count favors English in a Japanese sentence with a few English
terms.")

(defun my-ollama-rewrite-target-language (text)
  "Return the language to translate TEXT into, \"English\" or \"Japanese\".
English wins when kana and kanji outweigh the letters of other scripts, so an
English sentence with a Japanese name still goes into Japanese."
  (let ((japanese-count 0)
        (other-letter-count 0))
    (dolist (char (string-to-list text))
      (cond ((memq (aref char-script-table char) '(han kana))
             (cl-incf japanese-count))
            ((memq (get-char-code-property char 'general-category)
                   '(Lu Ll Lt Lm Lo))
             (cl-incf other-letter-count))))
    (if (> (* japanese-count my-ollama-rewrite--japanese-character-weight)
           other-letter-count)
        "English"
      "Japanese")))

(defun my-ollama-rewrite-render-prompt (command text)
  "Return the prompt of COMMAND for TEXT, trimmed."
  (let ((trimmed-text (string-trim text)))
    ;; The text goes in last, so that a placeholder typed in it stays as typed.
    (string-replace
     "{text}" trimmed-text
     (string-replace "{targetLanguage}"
                     (my-ollama-rewrite-target-language trimmed-text)
                     (my-ollama-rewrite-command-prompt-template command)))))

(defun my-ollama-rewrite-match-surrounding-whitespace (original answer)
  "Return ANSWER, trimmed, between the outer whitespace of ORIGINAL.
Replacing a region that ends with a newline thereby keeps the newline."
  (let* ((leading (and (string-match "\\`[[:space:]\n]*" original)
                       (match-string 0 original)))
         (trailing (and (string-match "[[:space:]\n]*\\'" original)
                        (match-string 0 original))))
    (concat leading (string-trim answer) trailing)))

(cl-defstruct (my-ollama-rewrite-session
               (:constructor my-ollama-rewrite--make-session))
  "One request of a rewrite command and the region it rewrites."
  (command nil :type my-ollama-rewrite-command)
  (start nil :type marker :documentation "Start of the region in the source.")
  (end nil :type marker :documentation "End of the region in the source.")
  (original "" :type string :documentation "Region text when the request began.")
  (answer "" :type string :documentation "Answer streamed so far.")
  (status 'streaming
          :documentation "`streaming', `done', or (failed MESSAGE)."))

(defvar-local my-ollama-rewrite--session nil
  "Session that the result buffer shows.")

(defvar-keymap my-ollama-rewrite-result-mode-map
  "RET" #'my-ollama-rewrite-replace
  "w" #'my-ollama-rewrite-copy
  "g" #'my-ollama-rewrite-retry
  "q" #'my-ollama-rewrite-quit)

(define-derived-mode my-ollama-rewrite-result-mode special-mode "Ollama-Rewrite"
  "Mode of the buffer that shows the answer of a rewrite command."
  (visual-line-mode 1))

;;;###autoload
(defun my-ollama-rewrite-proofread (start end)
  "Improve the English between START and END with the local Ollama model."
  (interactive "r")
  (my-ollama-rewrite--start my-ollama-rewrite-proofread-command start end))

;;;###autoload
(defun my-ollama-rewrite-translate (start end)
  "Translate the text between START and END between English and Japanese."
  (interactive "r")
  (my-ollama-rewrite--start my-ollama-rewrite-translate-command start end))

(defun my-ollama-rewrite-replace ()
  "Replace the region with the answer and close the result buffer."
  (interactive)
  (let ((session (my-ollama-rewrite--finished-session)))
    (let ((start (my-ollama-rewrite-session-start session))
          (end (my-ollama-rewrite-session-end session)))
      (unless (buffer-live-p (marker-buffer start))
        (user-error "The source buffer is gone"))
      (with-current-buffer (marker-buffer start)
        (unless (equal (buffer-substring-no-properties start end)
                       (my-ollama-rewrite-session-original session))
          (user-error "The region changed after the request; press g to ask again"))
        (save-excursion
          (goto-char start)
          (delete-region start end)
          (insert (my-ollama-rewrite-match-surrounding-whitespace
                   (my-ollama-rewrite-session-original session)
                   (my-ollama-rewrite-session-answer session))))))
    (my-ollama-rewrite-quit)))

(defun my-ollama-rewrite-copy ()
  "Copy the answer, trimmed, to the kill ring."
  (interactive)
  (kill-new (string-trim (my-ollama-rewrite-session-answer
                          (my-ollama-rewrite--finished-session))))
  (message "Copied the answer"))

(defun my-ollama-rewrite-retry ()
  "Ask the model again for the region of the current session."
  (interactive)
  (let ((session (my-ollama-rewrite--current-session)))
    (my-ollama-rewrite--abort)
    (my-ollama-rewrite--start (my-ollama-rewrite-session-command session)
                              (my-ollama-rewrite-session-start session)
                              (my-ollama-rewrite-session-end session))))

(defun my-ollama-rewrite-quit ()
  "Stop the request and close the result buffer."
  (interactive)
  (when-let* ((buffer (get-buffer my-ollama-rewrite-result-buffer-name)))
    (with-current-buffer buffer
      (my-ollama-rewrite--abort))
    (when-let* ((window (get-buffer-window buffer)))
      (quit-window nil window))
    (kill-buffer buffer)))

(defun my-ollama-rewrite--start (command start end)
  "Send the text between START and END to the model for COMMAND."
  (when (= start end)
    (user-error "Select the text to rewrite first"))
  (let* ((source (if (markerp start) (marker-buffer start) (current-buffer)))
         (session
          (with-current-buffer source
            (my-ollama-rewrite--make-session
             :command command
             :start (copy-marker start)
             :end (copy-marker end t)
             :original (buffer-substring-no-properties start end))))
         (buffer (get-buffer-create my-ollama-rewrite-result-buffer-name)))
    (with-current-buffer buffer
      (my-ollama-rewrite-result-mode)
      (setq my-ollama-rewrite--session session)
      (my-ollama-rewrite--render)
      (funcall my-ollama-rewrite-request-function
               (my-ollama-rewrite-render-prompt
                command (my-ollama-rewrite-session-original session))
               (my-ollama-rewrite--make-callback session #'my-ollama-rewrite--append)
               (my-ollama-rewrite--make-callback session #'my-ollama-rewrite--finish)
               (my-ollama-rewrite--make-callback session #'my-ollama-rewrite--fail)))
    (select-window (display-buffer buffer '(display-buffer-below-selected
                                            (window-height . fit-window-to-buffer))))))

(defun my-ollama-rewrite--make-callback (session handler)
  "Return a function that applies HANDLER to SESSION in the result buffer.
The function does nothing once the buffer shows another session or is gone,
which drops the late chunks of a request that q or g left behind."
  (lambda (&rest args)
    (when-let* ((buffer (get-buffer my-ollama-rewrite-result-buffer-name)))
      (with-current-buffer buffer
        (when (eq my-ollama-rewrite--session session)
          (apply handler session args)
          (my-ollama-rewrite--render))))))

(defun my-ollama-rewrite--append (session chunk)
  "Add CHUNK to the answer of SESSION."
  (setf (my-ollama-rewrite-session-answer session)
        (concat (my-ollama-rewrite-session-answer session) chunk)))

(defun my-ollama-rewrite--finish (session)
  "Mark the answer of SESSION as complete."
  (setf (my-ollama-rewrite-session-status session) 'done))

(defun my-ollama-rewrite--fail (session message)
  "Mark SESSION as failed with MESSAGE."
  (setf (my-ollama-rewrite-session-status session) (list 'failed message)))

(defun my-ollama-rewrite--render ()
  "Redraw the result buffer from its session."
  (let* ((session my-ollama-rewrite--session)
         (inhibit-read-only t))
    (erase-buffer)
    (insert (propertize (my-ollama-rewrite-command-title
                         (my-ollama-rewrite-session-command session))
                        'face 'bold)
            "\n"
            (propertize (string-trim (my-ollama-rewrite-session-original session))
                        'face 'shadow)
            "\n\n"
            (string-trim (my-ollama-rewrite-session-answer session))
            "\n\n"
            (propertize (my-ollama-rewrite--describe-status
                         (my-ollama-rewrite-session-status session))
                        'face 'help-key-binding))
    (goto-char (point-min))))

(defun my-ollama-rewrite--describe-status (status)
  "Return the footer line for STATUS."
  (pcase status
    ('streaming (format "Asking %s...  q: cancel" my-ollama-rewrite-model))
    ('done "RET: replace  w: copy  g: retry  q: close")
    (`(failed ,message)
     (format "Failed: %s  g: retry  q: close" message))))

(defun my-ollama-rewrite--current-session ()
  "Return the session of the result buffer, or signal a `user-error'."
  (or (when-let* ((buffer (get-buffer my-ollama-rewrite-result-buffer-name)))
        (buffer-local-value 'my-ollama-rewrite--session buffer))
      (user-error "No rewrite in progress")))

(defun my-ollama-rewrite--finished-session ()
  "Return the session when its answer is complete, or signal a `user-error'."
  (let ((session (my-ollama-rewrite--current-session)))
    (pcase (my-ollama-rewrite-session-status session)
      ('done session)
      ('streaming (user-error "The answer is not complete yet"))
      (`(failed ,message) (user-error "The request failed: %s" message)))))

(defun my-ollama-rewrite--abort ()
  "Stop the gptel request of the current buffer, when gptel runs one."
  (when (fboundp 'gptel-abort)
    (gptel-abort (current-buffer))))

(defun my-ollama-rewrite-request-with-gptel (prompt on-chunk on-done on-error)
  "Stream the answer to PROMPT from `my-ollama-rewrite-model' through gptel.
See `my-ollama-rewrite-request-function' for ON-CHUNK, ON-DONE and ON-ERROR."
  (require 'gptel)
  (let ((gptel-backend (my-ollama-make-gptel-backend))
        (gptel-model (intern my-ollama-rewrite-model))
        (gptel-use-tools nil)
        (gptel-use-context nil)
        ;; A thinking model such as gemma4 otherwise reasons for seconds
        ;; before the first word, and the rewrite needs no reasoning.
        (gptel--request-params '(:think :json-false)))
    (gptel-request prompt
      :buffer (current-buffer)
      :stream t
      ;; The default gptel directive asks for Japanese answers, which would
      ;; turn a proofread into a translation.
      :system "You rewrite text exactly as the user instructs."
      :callback
      (lambda (response info)
        (pcase response
          ((pred stringp) (funcall on-chunk response))
          ('t (funcall on-done))
          ;; Reasoning, tool calls and an abort carry no answer text.
          ((or 'abort (pred consp)) nil)
          (_ (funcall on-error (or (plist-get info :status) "no response"))))))))

(provide 'my-ollama-rewrite)
;;; my-ollama-rewrite.el ends here
