'use client';

import { CircleIcon, PencilIcon, SaveIcon, Trash2Icon } from 'lucide-react';
import { memo, useMemo, useState } from 'react';

import { Button } from '@/app/shared/button';
import { DropdownButton } from '@/app/shared/dropdown';
import { Input } from '@/app/shared/input/input';
import { useAppDispatch, useAppSelector } from '@/app/store/hooks';
import {
  selectIsDirty,
  selectLoadedProject,
} from '@/app/store/training-config';
import {
  loadProject,
  renameProject,
  setVersionLabel,
} from '@/app/store/training-config/thunks';
import type { LoadedProject } from '@/app/store/training-config/types';

import { MENU_ITEM_CLASS } from './menu-styles';
import { ModelBackendBadges } from './model-backend-badges';
import { ProjectListError } from './project-list-error';
import { RecentRuns } from './recent-runs';
import { useTrainingProjectList } from './use-training-project-list';

type ProjectSelectorProps = {
  onRequestSaveAs: () => void;
  onRequestDelete: () => void;
};

const ProjectSelectorComponent = ({
  onRequestSaveAs,
  onRequestDelete,
}: ProjectSelectorProps) => {
  const loadedProject = useAppSelector(selectLoadedProject);
  const isDirty = useAppSelector(selectIsDirty);

  const triggerLabel = loadedProject ? (
    <span className="flex items-center gap-1.5">
      <span className="font-medium">{loadedProject.name}</span>
      <span className="text-slate-400">
        · v{loadedProject.version}
        {loadedProject.versionLabel ? ` · ${loadedProject.versionLabel}` : ''}
      </span>
      {isDirty && (
        <CircleIcon
          className="h-2 w-2 fill-amber-500 text-amber-500"
          aria-label="Unsaved changes"
        />
      )}
    </span>
  ) : (
    <span className="flex items-center gap-1.5 text-slate-600 dark:text-slate-400">
      Unsaved
    </span>
  );

  return (
    <DropdownButton
      label={triggerLabel}
      aria-label="Loaded project"
      menuClassName="min-w-72"
    >
      {(close) => (
        <PopupContent
          loadedProject={loadedProject}
          onRequestSaveAs={() => {
            close();
            onRequestSaveAs();
          }}
          onRequestDelete={() => {
            close();
            onRequestDelete();
          }}
          onClose={close}
        />
      )}
    </DropdownButton>
  );
};

export const ProjectSelector = memo(ProjectSelectorComponent);

// ---------------------------------------------------------------------------
// Popup content — hosted inside <Popup>. Popup only renders its children
// while open, so this subcomponent mounts fresh on each open. That resets
// the inline rename/label-edit state without needing cleanup effects.
// ---------------------------------------------------------------------------

type PopupContentProps = {
  loadedProject: LoadedProject | null;
  onRequestSaveAs: () => void;
  onRequestDelete: () => void;
  onClose: () => void;
};

const PopupContent = ({
  loadedProject,
  onRequestSaveAs,
  onRequestDelete,
  onClose,
}: PopupContentProps) => {
  const dispatch = useAppDispatch();
  // Fetch the fresh project list on mount (popup just opened). It backs the
  // loaded project's version list.
  const { projects, status, error, reload } = useTrainingProjectList(true);
  const isReady = status === 'ready';
  const [isRenaming, setIsRenaming] = useState(false);
  const [renameValue, setRenameValue] = useState('');
  const [labelEditVersion, setLabelEditVersion] = useState<number | null>(null);
  const [labelValue, setLabelValue] = useState('');
  // The list is fetched once per open, so label edits are overlaid on it.
  const [labelOverrides, setLabelOverrides] = useState<
    Record<number, string | null>
  >({});

  const summary = useMemo(() => {
    if (!loadedProject || !isReady) return null;
    const project = projects.find((p) => p.id === loadedProject.id);
    if (!project) return null;
    return {
      ...project,
      versions: project.versions.map((v) =>
        v.version in labelOverrides
          ? { ...v, label: labelOverrides[v.version]! }
          : v,
      ),
    };
  }, [projects, isReady, loadedProject, labelOverrides]);

  const handleSwitchVersion = (version: number) => {
    if (!loadedProject) return;
    onClose();
    void dispatch(loadProject(loadedProject.id, version));
  };

  const startRename = () => {
    if (!loadedProject) return;
    setRenameValue(loadedProject.name);
    setIsRenaming(true);
  };

  const commitRename = () => {
    if (!loadedProject) return;
    const trimmed = renameValue.trim();
    if (trimmed && trimmed !== loadedProject.name) {
      void dispatch(renameProject(loadedProject.id, trimmed));
    }
    setIsRenaming(false);
  };

  const startLabelEdit = (version: number, currentLabel: string | null) => {
    setLabelEditVersion(version);
    setLabelValue(currentLabel ?? '');
  };

  const commitLabelEdit = () => {
    if (!loadedProject || labelEditVersion === null) return;
    const next = labelValue.trim() || null;
    void dispatch(
      setVersionLabel(loadedProject.id, labelEditVersion, next),
    ).then((updated) => {
      if (updated) {
        setLabelOverrides((prev) => ({
          ...prev,
          [updated.version]: updated.label,
        }));
      }
    });
    setLabelEditVersion(null);
  };

  return (
    <div className="flex flex-col divide-y divide-slate-100 dark:divide-slate-700">
      {status === 'error' && (
        <div className="p-2">
          <ProjectListError error={error} onRetry={reload} />
        </div>
      )}

      {loadedProject && (
        <>
          <div className="p-2">
            {isRenaming ? (
              <div className="flex gap-1">
                <Input
                  size="sm"
                  autoFocus
                  value={renameValue}
                  onChange={(e) => setRenameValue(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') commitRename();
                    if (e.key === 'Escape') setIsRenaming(false);
                  }}
                  className="flex-1"
                />
                <Button size="sm" onClick={commitRename}>
                  Save
                </Button>
              </div>
            ) : (
              <div className="flex items-center justify-between gap-2 px-1">
                <span className="truncate font-medium text-slate-700 dark:text-slate-200">
                  {loadedProject.name}
                </span>
                <button
                  type="button"
                  onClick={startRename}
                  className="cursor-pointer rounded-sm p-1 text-slate-400 transition-colors hover:bg-slate-100 hover:text-slate-700 dark:hover:bg-slate-700 dark:hover:text-slate-200"
                  aria-label="Rename project"
                >
                  <PencilIcon className="h-3.5 w-3.5" />
                </button>
              </div>
            )}
          </div>

          <div className="flex max-h-80 flex-col overflow-auto p-1">
            {summary?.versions
              .slice()
              .reverse()
              .map((v) => {
                const isActive = loadedProject.version === v.version;
                const isEditing = labelEditVersion === v.version;
                return (
                  <div
                    key={v.version}
                    className={`flex items-center gap-1 rounded-md px-2 py-1 transition-colors ${
                      isActive
                        ? 'bg-sky-50 text-sky-800 dark:bg-sky-900/30 dark:text-sky-200'
                        : 'hover:bg-slate-100 dark:hover:bg-slate-700/50'
                    }`}
                  >
                    {isEditing ? (
                      <>
                        <span className="text-sm text-slate-500 tabular-nums">
                          v{v.version}
                        </span>
                        <Input
                          size="sm"
                          autoFocus
                          placeholder="label"
                          value={labelValue}
                          onChange={(e) => setLabelValue(e.target.value)}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter') commitLabelEdit();
                            if (e.key === 'Escape') setLabelEditVersion(null);
                          }}
                          className="flex-1"
                        />
                        <Button size="sm" onClick={commitLabelEdit}>
                          Set
                        </Button>
                      </>
                    ) : (
                      <>
                        <button
                          type="button"
                          onClick={() => handleSwitchVersion(v.version)}
                          className="flex min-w-0 flex-1 cursor-pointer flex-col gap-0.5 text-left"
                        >
                          {/* With a label the badges drop to their own line;
                              without one they sit beside the version number. */}
                          <span className="flex items-center gap-2">
                            <span className="text-sm font-medium tabular-nums">
                              v{v.version}
                            </span>
                            {v.label ? (
                              <span className="truncate text-xs text-slate-500">
                                {v.label}
                              </span>
                            ) : (
                              <ModelBackendBadges version={v} />
                            )}
                          </span>
                          {v.label && <ModelBackendBadges version={v} />}
                        </button>
                        <button
                          type="button"
                          onClick={() => startLabelEdit(v.version, v.label)}
                          className="cursor-pointer rounded-sm p-1 text-slate-400 transition-colors hover:bg-slate-200 hover:text-slate-700 dark:hover:bg-slate-600 dark:hover:text-slate-200"
                          aria-label={`Edit label for v${v.version}`}
                        >
                          <PencilIcon className="h-3 w-3" />
                        </button>
                      </>
                    )}
                  </div>
                );
              })}
            {summary && summary.versions.length === 0 && (
              <p className="px-2 py-1 text-xs text-slate-400">
                No versions yet.
              </p>
            )}
          </div>
        </>
      )}

      <div className="flex flex-col">
        <button
          type="button"
          onClick={onRequestSaveAs}
          className={MENU_ITEM_CLASS}
        >
          <SaveIcon className="h-4 w-4" />
          Save As…
        </button>

        {loadedProject && (
          <button
            type="button"
            onClick={onRequestDelete}
            className={MENU_ITEM_CLASS}
          >
            <Trash2Icon className="h-4 w-4" />
            Delete this project / version…
          </button>
        )}
      </div>

      {loadedProject && (
        <RecentRuns project={loadedProject} onClose={onClose} />
      )}
    </div>
  );
};
