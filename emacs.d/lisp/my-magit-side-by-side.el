;;; my-magit-side-by-side.el --- Side-by-side diff in Magit revision buffers -*- lexical-binding: t; -*-

;;; Commentary:
;; `my-magit-side-by-side-mode' draws each hunk of a revision buffer
;; (`magit-show-commit') in two columns: the old file on the left and the
;; new file on the right.  The commit header, message, diffstat and file
;; sections stay Magit's own, so section navigation and folding work as
;; before.
;;
;; The mode wraps `magit-diff-wash-hunk', which turns the raw lines of one
;; hunk into a section.  In a revision buffer the wrapper replaces those
;; lines with side-by-side rows.  Other buffers keep the stacked diff,
;; because staging and discarding read the hunk text as a patch.
;;
;; The rows are drawn for the window width at refresh time.  Press `g'
;; after resizing the window to draw them again.

;;; Code:

(require 'magit)
(require 'my-magit-side-by-side-model)

(defconst my-magit-side-by-side--hunk-header-re
  "^@@ -\\([0-9]+\\)\\(?:,[0-9]+\\)? \\+\\([0-9]+\\)\\(?:,[0-9]+\\)? @@"
  "Header of a hunk with exactly one old and one new range.
A merge commit shows combined hunks (\"@@@\"), which keep the stacked diff.")

(defconst my-magit-side-by-side--minimum-text-width 10
  "Narrowest text column, in characters, kept in a small window.")

(defconst my-magit-side-by-side--minimum-number-width 4
  "Fewest digits reserved for a line number.
Hunks of files under 10000 lines then share one divider column, so the
divider does not jump from hunk to hunk.")

(defvar-keymap my-magit-side-by-side-hunk-section-map
  :doc "Keymap for a side-by-side hunk of a revision buffer."
  "<remap> <magit-visit-thing>" #'my-magit-side-by-side-visit-file)

;; Magit finds a section's keymap through the `keymap' slot of its class,
;; so the hunk needs a class of its own.  It does not reuse
;; `magit-hunk-section', whose painting and apply commands read the hunk
;; text as a unified diff.
(defclass my-magit-side-by-side-hunk-section (magit-section)
  ((keymap :initform 'my-magit-side-by-side-hunk-section-map))
  "Section of a hunk drawn in two columns.
The value is a list of the first old and the first new line number.")

(defun my-magit-side-by-side--text-width (number-width)
  "Return the text column width for line numbers of NUMBER-WIDTH digits."
  (let* ((window (or (get-buffer-window (current-buffer)) (selected-window)))
         ;; A text terminal wraps a line that reaches its last column.
         (usable-width (1- (window-body-width window)))
         (column-width (/ (- usable-width
                             (string-width my-magit-side-by-side-model-divider))
                          2)))
    (max my-magit-side-by-side--minimum-text-width
         (- column-width number-width 1))))

(defun my-magit-side-by-side--take-hunk-body ()
  "Delete the hunk body after point and return its lines.
The body ends before the first line that no diff marker starts."
  (let ((body-start (point)))
    (while (not (or (eobp) (looking-at "^[^-+ \\\\]")))
      (forward-line))
    (split-string (delete-and-extract-region body-start (point)) "\n" t)))

(defun my-magit-side-by-side--insert-rows (rows)
  "Insert ROWS, one screen line each, at point."
  (let* ((number-width (max my-magit-side-by-side--minimum-number-width
                            (my-magit-side-by-side-model-number-width rows)))
         (text-width (my-magit-side-by-side--text-width number-width)))
    (dolist (row rows)
      (insert (propertize (my-magit-side-by-side-model-format-row
                           row number-width text-width)
                          'my-magit-side-by-side-new-line
                          (my-magit-side-by-side-row-new-line row))
              "\n"))))

(defun my-magit-side-by-side--insert-hunk ()
  "Wash the hunk at point into a side-by-side section.
Point is at the hunk header, which matched
`my-magit-side-by-side--hunk-header-re'."
  (let ((old-start (string-to-number (match-string 1)))
        (new-start (string-to-number (match-string 2)))
        (heading-start (point)))
    (magit-insert-section
        (my-magit-side-by-side-hunk-section (list old-start new-start))
      (forward-line)
      (put-text-property heading-start (point)
                         'font-lock-face 'magit-diff-hunk-heading)
      (magit-insert-heading)
      (my-magit-side-by-side--insert-rows
       (my-magit-side-by-side-model-parse-hunk
        (my-magit-side-by-side--take-hunk-body) old-start new-start)))
    t))

(defun my-magit-side-by-side--wash-hunk (wash-hunk)
  "Wash the hunk at point side by side in a revision buffer.
Elsewhere call WASH-HUNK, the original `magit-diff-wash-hunk'."
  (if (and (derived-mode-p 'magit-revision-mode)
           (looking-at my-magit-side-by-side--hunk-header-re))
      (my-magit-side-by-side--insert-hunk)
    (funcall wash-hunk)))

(defun my-magit-side-by-side-visit-file ()
  "Visit the file of the hunk at point, at the new line of the current row.
The file is the one in the working tree, which may differ from the
revision shown."
  (interactive)
  (let* ((section (magit-current-section))
         (file (magit-section-parent-value section))
         (line (or (get-text-property (point) 'my-magit-side-by-side-new-line)
                   (cadr (oref section value))))
         (path (expand-file-name file (magit-toplevel))))
    (unless (file-exists-p path)
      (user-error "%s does not exist in the working tree" file))
    (pop-to-buffer (find-file-noselect path))
    (goto-char (point-min))
    (forward-line (1- line))))

(defun my-magit-side-by-side--refresh-revision-buffers ()
  "Redraw every live revision buffer."
  (dolist (buffer (buffer-list))
    (with-current-buffer buffer
      (when (derived-mode-p 'magit-revision-mode)
        (magit-refresh-buffer)))))

;;;###autoload
(define-minor-mode my-magit-side-by-side-mode
  "Show the hunks of Magit revision buffers in two columns."
  :global t
  :group 'magit-diff
  (if my-magit-side-by-side-mode
      (advice-add 'magit-diff-wash-hunk :around #'my-magit-side-by-side--wash-hunk)
    (advice-remove 'magit-diff-wash-hunk #'my-magit-side-by-side--wash-hunk))
  (my-magit-side-by-side--refresh-revision-buffers))

(provide 'my-magit-side-by-side)
;;; my-magit-side-by-side.el ends here
