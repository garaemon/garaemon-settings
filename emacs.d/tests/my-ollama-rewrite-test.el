;;; my-ollama-rewrite-test.el --- Tests for the region rewrite commands -*- lexical-binding: t; -*-

;;; Commentary:
;; The tests replace `my-ollama-rewrite-request-function' with a stub that
;; hands its callbacks to the test, so they stream an answer without a running
;; Ollama server or gptel.
;;
;; Japanese test text is spelled with \u escapes to keep the file ASCII.
;;
;; Run with:
;;
;;   emacs -Q --batch -L lisp -l ert \
;;     -l tests/my-ollama-rewrite-test.el -f ert-run-tests-batch-and-exit

;;; Code:

(require 'ert)
(require 'my-ollama-rewrite)

(cl-defstruct (my-ollama-rewrite-test--request
               (:constructor my-ollama-rewrite-test--make-request))
  "A request that the stub received, with the callbacks to drive it."
  (prompt "" :type string)
  (on-chunk #'ignore :type function)
  (on-done #'ignore :type function)
  (on-error #'ignore :type function))

(defmacro my-ollama-rewrite-test--with-source (text &rest body)
  "Run BODY in a buffer holding TEXT, fully selected, with a stub request.
BODY sees the received request as `received-request' after a command runs,
and the buffer holding TEXT as `source-buffer', because the command selects
the result window."
  (declare (indent 1))
  `(let* ((received-request nil)
          (my-ollama-rewrite-request-function
           (lambda (prompt on-chunk on-done on-error)
             (setq received-request
                   (my-ollama-rewrite-test--make-request
                    :prompt prompt :on-chunk on-chunk
                    :on-done on-done :on-error on-error)))))
     (with-temp-buffer
       (insert ,text)
       (let ((source-buffer (current-buffer)))
         (ignore source-buffer)
         (unwind-protect
             (progn ,@body)
           (when (get-buffer my-ollama-rewrite-result-buffer-name)
             (kill-buffer my-ollama-rewrite-result-buffer-name)))))))

(defun my-ollama-rewrite-test--stream (request &rest chunks)
  "Feed CHUNKS to REQUEST and finish it."
  (dolist (chunk chunks)
    (funcall (my-ollama-rewrite-test--request-on-chunk request) chunk))
  (funcall (my-ollama-rewrite-test--request-on-done request)))

(defun my-ollama-rewrite-test--run-in-result-buffer (command)
  "Call COMMAND interactively in the result buffer."
  (with-current-buffer my-ollama-rewrite-result-buffer-name
    (call-interactively command)))

(ert-deftest my-ollama-rewrite-should-translate-english-into-japanese ()
  (should (equal (my-ollama-rewrite-target-language "I have a pen.") "Japanese")))

(ert-deftest my-ollama-rewrite-should-translate-japanese-into-english ()
  (should (equal (my-ollama-rewrite-target-language
                  "\u3053\u308c\u306f\u30da\u30f3\u3067\u3059\u3002")
                 "English")))

(ert-deftest my-ollama-rewrite-should-translate-japanese-with-english-terms-into-english ()
  (should (equal (my-ollama-rewrite-target-language
                  "Emacs\u306e\u8a2d\u5b9a\u3092git\u3067\u7ba1\u7406\u3059\u308b")
                 "English")))

(ert-deftest my-ollama-rewrite-should-put-the-trimmed-text-into-the-prompt ()
  (let ((prompt (my-ollama-rewrite-render-prompt
                 my-ollama-rewrite-proofread-command "  i has a pen \n")))
    (should (string-search "<text>\ni has a pen\n</text>" prompt))))

(ert-deftest my-ollama-rewrite-should-put-the-target-language-into-the-prompt ()
  (let ((prompt (my-ollama-rewrite-render-prompt
                 my-ollama-rewrite-translate-command
                 "\u3053\u308c\u306f\u30da\u30f3\u3067\u3059\u3002")))
    (should (string-search "into English." prompt))))

(ert-deftest my-ollama-rewrite-should-keep-a-placeholder-typed-in-the-text ()
  (let ((prompt (my-ollama-rewrite-render-prompt
                 my-ollama-rewrite-translate-command "write {targetLanguage}")))
    (should (string-search "write {targetLanguage}" prompt))))

(ert-deftest my-ollama-rewrite-should-keep-the-whitespace-around-the-selection ()
  (should (equal (my-ollama-rewrite-match-surrounding-whitespace
                  "  i has a pen\n" "\nI have a pen.  ")
                 "  I have a pen.\n")))

(ert-deftest my-ollama-rewrite-should-send-the-region-to-the-model ()
  (my-ollama-rewrite-test--with-source "i has a pen"
    (my-ollama-rewrite-proofread (point-min) (point-max))
    (should (string-search "i has a pen"
                           (my-ollama-rewrite-test--request-prompt received-request)))))

(ert-deftest my-ollama-rewrite-should-show-the-streamed-answer ()
  (my-ollama-rewrite-test--with-source "i has a pen"
    (my-ollama-rewrite-proofread (point-min) (point-max))
    (my-ollama-rewrite-test--stream received-request "I have " "a pen.")
    (should (equal (my-ollama-rewrite-session-answer my-ollama-rewrite--session)
                   "I have a pen."))))

(ert-deftest my-ollama-rewrite-should-replace-the-region-with-the-answer ()
  (my-ollama-rewrite-test--with-source "Before: i has a pen\nAfter"
    (my-ollama-rewrite-proofread 9 20)
    (my-ollama-rewrite-test--stream received-request "I have a pen.")
    (my-ollama-rewrite-test--run-in-result-buffer #'my-ollama-rewrite-replace)
    (should (equal (with-current-buffer source-buffer (buffer-string))
                   "Before: I have a pen.\nAfter"))))

(ert-deftest my-ollama-rewrite-should-close-the-result-after-replacing ()
  (my-ollama-rewrite-test--with-source "i has a pen"
    (my-ollama-rewrite-proofread (point-min) (point-max))
    (my-ollama-rewrite-test--stream received-request "I have a pen.")
    (my-ollama-rewrite-test--run-in-result-buffer #'my-ollama-rewrite-replace)
    (should-not (get-buffer my-ollama-rewrite-result-buffer-name))))

(ert-deftest my-ollama-rewrite-should-refuse-to-replace-before-the-answer-ends ()
  (my-ollama-rewrite-test--with-source "i has a pen"
    (my-ollama-rewrite-proofread (point-min) (point-max))
    (funcall (my-ollama-rewrite-test--request-on-chunk received-request) "I have")
    (should-error (my-ollama-rewrite-test--run-in-result-buffer
                   #'my-ollama-rewrite-replace)
                  :type 'user-error)))

(ert-deftest my-ollama-rewrite-should-refuse-to-replace-an-edited-region ()
  (my-ollama-rewrite-test--with-source "i has a pen"
    (my-ollama-rewrite-proofread (point-min) (point-max))
    (my-ollama-rewrite-test--stream received-request "I have a pen.")
    (with-current-buffer source-buffer
      (goto-char (point-min))
      (insert "x"))
    (should-error (my-ollama-rewrite-test--run-in-result-buffer
                   #'my-ollama-rewrite-replace)
                  :type 'user-error)))

(ert-deftest my-ollama-rewrite-should-refuse-to-replace-after-a-failure ()
  (my-ollama-rewrite-test--with-source "i has a pen"
    (my-ollama-rewrite-proofread (point-min) (point-max))
    (funcall (my-ollama-rewrite-test--request-on-error received-request)
             "connection refused")
    (should-error (my-ollama-rewrite-test--run-in-result-buffer
                   #'my-ollama-rewrite-replace)
                  :type 'user-error)))

(ert-deftest my-ollama-rewrite-should-copy-the-trimmed-answer ()
  (my-ollama-rewrite-test--with-source "\u3053\u308c\u306f\u30da\u30f3\u3067\u3059\u3002"
    (let ((kill-ring nil))
      (my-ollama-rewrite-translate (point-min) (point-max))
      (my-ollama-rewrite-test--stream received-request "This is a pen.\n")
      (my-ollama-rewrite-test--run-in-result-buffer #'my-ollama-rewrite-copy)
      (should (equal (current-kill 0) "This is a pen.")))))

(ert-deftest my-ollama-rewrite-should-ignore-chunks-after-the-result-closes ()
  (my-ollama-rewrite-test--with-source "i has a pen"
    (my-ollama-rewrite-proofread (point-min) (point-max))
    (my-ollama-rewrite-test--run-in-result-buffer #'my-ollama-rewrite-quit)
    (my-ollama-rewrite-test--stream received-request "I have a pen.")
    (should-not (get-buffer my-ollama-rewrite-result-buffer-name))))

(provide 'my-ollama-rewrite-test)
;;; my-ollama-rewrite-test.el ends here
