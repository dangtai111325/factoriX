import type { CommissionResult } from '../../lib/commissioning';

/** Guide the next check without guessing which device or network setting caused the failure. */
export function commissioningNextStep(result: CommissionResult): string {
  const failed = result.stages.find(({ status }) => status === 'FAILED')?.stage;
  const code = result.errorCode;
  if (result.passed) {
    if (result.stages.some((s) => s.stage === 'AUTH' && s.status === 'SKIPPED')) {
      return 'Authentication is still unverified. Edit this connection, enter a protected data path and test again.';
    }
    if (!result.stages.some((s) => ['READ', 'MAP', 'SAMPLE', 'SUBSCRIBE'].includes(s.stage))) {
      return 'Connection only. Use Add Data to map a field and verify its value before starting collection.';
    }
    return '';
  }
  if (code === 'POST_READ_CONFIRMATION_REQUIRED' || code === 'POST_READ_STALE') return 'Open Edit Connection. Verify the POST path only reads data before confirming the test.';
  if (code === 'EDGE_NOT_ENROLLED' || code === 'EDGE_NOT_STARTED' || failed === 'EDGE_ENROLLMENT') return 'Check that the collector on this Edge is running and enrolled, then retry.';
  if (code === 'SQL_TIMESTAMP_INVALID') return 'Choose a valid timestamp column in Source address or select Collector time. Run the mapping test again.';
  if (code === 'SECURITY') return 'Verify the trusted certificate, server name and validity dates on this Edge.';
  if (code === 'NOT_ALLOWLISTED') return 'Ask the Edge administrator to check the approved endpoint for this connection.';
  if (failed === 'REACH') return 'Check the address and port in Edit Connection. Verify that the Edge can reach the device on its network, then test again.';
  if (failed === 'AUTH') return 'Check the authentication method and account permissions on the device. Update the saved credential if needed, then test again.';
  if (failed === 'MAP') return 'Return to Map fields. Check the listed keys, source addresses, data types and nullable settings, then rerun the test.';
  if (failed === 'SUBSCRIBE') return 'Verify the subscription filter and read permission at the source, then subscribe again.';
  if (failed === 'READ' || failed === 'SAMPLE') return 'Check the source address, access rights and whether the source is returning values. Retry once a fresh sample is available.';
  return 'Review the failing stage above. Check the saved connection and test again before starting collection.';
}
