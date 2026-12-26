import React from 'react';

export interface TabItem {
  id: string;
  label: string;
  count?: number | string;
  icon?: React.ReactNode;
}

interface TabsProps {
  tabs: TabItem[];
  activeTab: string;
  onChange: (id: string) => void;
  className?: string;
}

export const Tabs: React.FC<TabsProps> = ({ tabs, activeTab, onChange, className = '' }) => {
  return (
    <div role="tablist" className={`flex items-center gap-6 overflow-x-auto border-b border-fx-border ${className}`}>
      {tabs.map((tab) => {
        const isActive = activeTab === tab.id;
        return (
          <button
            key={tab.id}
            type="button"
            role="tab"
            aria-selected={isActive}
            onClick={() => onChange(tab.id)}
            className={`shrink-0 whitespace-nowrap pb-3 text-[13px] focus-visible:-outline-offset-2 font-semibold flex items-center gap-2 border-b-2 transition-all cursor-pointer ${
              isActive
                ? 'border-fx-primary text-fx-primary'
                : 'border-transparent text-fx-muted hover:text-[#111B37]'
            }`}
          >
            {tab.icon && <span className="w-4 h-4">{tab.icon}</span>}
            <span>{tab.label}</span>
            {tab.count !== undefined && (
              <span
                className={`px-1.5 py-0.5 rounded-full text-[12px] font-bold ${
                  isActive ? 'bg-[#FFF0F1] text-fx-primary' : 'bg-[#F1F5FA] text-fx-muted'
                }`}
              >
                {tab.count}
              </span>
            )}
          </button>
        );
      })}
    </div>
  );
};
