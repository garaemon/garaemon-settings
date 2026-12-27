;;; my-magit-side-by-side-model.el --- Rows of a side-by-side hunk -*- lexical-binding: t; -*-

;;; Commentary:
;; Pure layer of `my-magit-side-by-side': it turns the body of a unified
;; diff hunk into rows with an old (left) and a new (right) cell, and
;; formats a row into two fixed-width columns.  Nothing here needs Magit,
;; so tests/my-magit-side-by-side-model-test.el runs without it.

;;; Code:

(require 'cl-lib)
(require 'subr-x)

(defface my-magit-side-by-side-removed
  '((t :inherit magit-diff-removed :extend nil))
  "Face for a line that the revision removed."
  :group 'magit-diff)

(defface my-magit-side-by-side-added
  '((t :inherit magit-diff-added :extend nil))
  "Face for a line that the revision added."
  :group 'magit-diff)

(defface my-magit-side-by-side-context
  '((t :inherit magit-diff-context :extend nil))
  "Face for a line that both sides share."
  :group 'magit-diff)

(defface my-magit-side-by-side-line-number
  '((t :inherit line-number))
  "Face for the line numbers in front of each column."
  :group 'magit-diff)

(defface my-magit-side-by-side-divider
  '((t :inherit shadow))
  "Face for the bar between the two columns."
  :group 'magit-diff)

(defconst my-magit-side-by-side-model-divider "│"
  "Text drawn between the old and the new column.")

(defconst my-magit-side-by-side-model-ellipsis "…"
  "Text that ends a line truncated to its column.")

(cl-defstruct (my-magit-side-by-side-cell
               (:constructor my-magit-side-by-side-make-cell))
  "One side of a row: a line of the old or the new file."
  (number 0 :type integer :documentation "Line number in its file.")
  (text "" :type string :documentation "Line without the diff marker.")
  (kind 'context :type (member context removed added)))

(cl-defstruct (my-magit-side-by-side-row
               (:constructor my-magit-side-by-side-make-row))
  "A screen line of the side-by-side hunk.
LEFT or RIGHT is nil where the other side has a line without a partner."
  (left nil :type (or null my-magit-side-by-side-cell))
  (right nil :type (or null my-magit-side-by-side-cell))
  (new-line 0 :type integer
            :documentation "Line of the new file that the row stands for.
A removed line has no new number of its own, so it takes the number of
the new line that follows it."))

(cl-defstruct (my-magit-side-by-side-model--state
               (:constructor my-magit-side-by-side-model--make-state))
  "Cursor of `my-magit-side-by-side-model-parse-hunk' over the hunk body."
  (old-line 0 :type integer)
  (new-line 0 :type integer)
  (removed nil :type list :documentation "Pending removed cells, newest first.")
  (added nil :type list :documentation "Pending added cells, newest first.")
  (rows nil :type list :documentation "Finished rows, newest first."))

(defun my-magit-side-by-side-model--flush (state)
  "Move the pending change block of STATE into its rows.
The Nth removed line shares a row with the Nth added line."
  (let* ((removed (reverse (my-magit-side-by-side-model--state-removed state)))
         (added (reverse (my-magit-side-by-side-model--state-added state)))
         (row-count (max (length removed) (length added)))
         (first-new-line (- (my-magit-side-by-side-model--state-new-line state)
                            (length added))))
    (dotimes (index row-count)
      (let ((right (nth index added)))
        (push (my-magit-side-by-side-make-row
               :left (nth index removed)
               :right right
               :new-line (if right
                             (my-magit-side-by-side-cell-number right)
                           (+ first-new-line (length added))))
              (my-magit-side-by-side-model--state-rows state))))
    (setf (my-magit-side-by-side-model--state-removed state) nil
          (my-magit-side-by-side-model--state-added state) nil)))

(defun my-magit-side-by-side-model--consume (state line)
  "Add the hunk body LINE to STATE."
  (let ((marker (if (string-empty-p line) ?\s (aref line 0)))
        (text (if (string-empty-p line) "" (substring line 1))))
    (pcase marker
      (?- (push (my-magit-side-by-side-make-cell
                 :number (my-magit-side-by-side-model--state-old-line state)
                 :text text :kind 'removed)
                (my-magit-side-by-side-model--state-removed state))
          (cl-incf (my-magit-side-by-side-model--state-old-line state)))
      (?+ (push (my-magit-side-by-side-make-cell
                 :number (my-magit-side-by-side-model--state-new-line state)
                 :text text :kind 'added)
                (my-magit-side-by-side-model--state-added state))
          (cl-incf (my-magit-side-by-side-model--state-new-line state)))
      ;; "\ No newline at end of file" annotates the previous line.
      (?\\ nil)
      (_ (my-magit-side-by-side-model--flush state)
         (let ((old-line (my-magit-side-by-side-model--state-old-line state))
               (new-line (my-magit-side-by-side-model--state-new-line state)))
           (push (my-magit-side-by-side-make-row
                  :left (my-magit-side-by-side-make-cell
                         :number old-line :text text :kind 'context)
                  :right (my-magit-side-by-side-make-cell
                          :number new-line :text text :kind 'context)
                  :new-line new-line)
                 (my-magit-side-by-side-model--state-rows state))
           (cl-incf (my-magit-side-by-side-model--state-old-line state))
           (cl-incf (my-magit-side-by-side-model--state-new-line state)))))))

(defun my-magit-side-by-side-model-parse-hunk (lines old-start new-start)
  "Return the rows of a hunk whose body is LINES.
LINES keep their leading diff marker.  OLD-START and NEW-START are the
first line numbers from the hunk header \"@@ -OLD-START +NEW-START @@\"."
  (let ((state (my-magit-side-by-side-model--make-state
                :old-line old-start :new-line new-start)))
    (dolist (line lines)
      (my-magit-side-by-side-model--consume state line))
    (my-magit-side-by-side-model--flush state)
    (nreverse (my-magit-side-by-side-model--state-rows state))))

(defun my-magit-side-by-side-model-number-width (rows)
  "Return the number of digits of the largest line number in ROWS."
  (let ((largest 1))
    (dolist (row rows)
      (dolist (cell (list (my-magit-side-by-side-row-left row)
                          (my-magit-side-by-side-row-right row)))
        (when cell
          (setq largest (max largest (my-magit-side-by-side-cell-number cell))))))
    (length (number-to-string largest))))

(defun my-magit-side-by-side-model-expand-tabs (text tab-stop)
  "Return TEXT with each tab replaced by spaces up to the next TAB-STOP column."
  (if (not (string-search "\t" text))
      text
    (let ((column 0)
          (pieces nil))
      (dolist (char (string-to-list text))
        (if (eq char ?\t)
            (let ((spaces (- tab-stop (% column tab-stop))))
              (push (make-string spaces ?\s) pieces)
              (cl-incf column spaces))
          (push (string char) pieces)
          (cl-incf column (char-width char))))
      (apply #'concat (nreverse pieces)))))

(defun my-magit-side-by-side-model--cell-face (cell)
  "Return the face for the text of CELL."
  (pcase (my-magit-side-by-side-cell-kind cell)
    ('removed 'my-magit-side-by-side-removed)
    ('added 'my-magit-side-by-side-added)
    ('context 'my-magit-side-by-side-context)))

(defun my-magit-side-by-side-model--format-cell (cell number-width text-width)
  "Return CELL as NUMBER-WIDTH digits, a space and TEXT-WIDTH columns of text.
A nil CELL yields blanks of the same width."
  (if (null cell)
      (make-string (+ number-width 1 text-width) ?\s)
    (concat
     (propertize (format (format "%%%dd " number-width)
                         (my-magit-side-by-side-cell-number cell))
                 'font-lock-face 'my-magit-side-by-side-line-number)
     (propertize (truncate-string-to-width
                  (my-magit-side-by-side-model-expand-tabs
                   (my-magit-side-by-side-cell-text cell) tab-width)
                  text-width 0 ?\s my-magit-side-by-side-model-ellipsis)
                 'font-lock-face (my-magit-side-by-side-model--cell-face cell)))))

(defun my-magit-side-by-side-model-format-row (row number-width text-width)
  "Return ROW as one line of text without the trailing newline.
Each side takes NUMBER-WIDTH digits, a space and TEXT-WIDTH columns."
  (concat
   (my-magit-side-by-side-model--format-cell
    (my-magit-side-by-side-row-left row) number-width text-width)
   (propertize my-magit-side-by-side-model-divider
               'font-lock-face 'my-magit-side-by-side-divider)
   (my-magit-side-by-side-model--format-cell
    (my-magit-side-by-side-row-right row) number-width text-width)))

(provide 'my-magit-side-by-side-model)
;;; my-magit-side-by-side-model.el ends here
