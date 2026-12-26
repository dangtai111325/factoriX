import { Clock } from 'lucide-react';
import { Link, useLocation } from 'react-router-dom';
import { buttonClassName } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { FeaturePage } from '../../components/common/FeaturePage';
import { analysisSections, analysisTitle } from './analysisNavigation';

export function ComingSoonPage() {
  const { pathname } = useLocation();
  const active = analysisSections.find(section => section.path === pathname.replace(/\/$/, '')) ?? analysisSections[0];
  return (
    <FeaturePage title={analysisTitle} tabs={analysisSections} activePath={active.path}
      action={<span className="inline-flex items-center gap-1.5 rounded-control bg-fx-bg-soft px-2 py-1 text-xs font-semibold text-fx-body">
        <Clock aria-hidden="true" size={14} /> Coming soon
      </span>}>
      <Card title={active.label}>
        <p className="mb-4 text-fx-muted">
          {active.label} is planned for a future release. Use Historian to compare recorded signals now.
        </p>
        <Link to="/historian/historian" className={buttonClassName('outline', 'sm')}>Open Historian</Link>
      </Card>
    </FeaturePage>
  );
}
