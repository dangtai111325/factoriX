import React from 'react';
import type { StructuredProtocol } from '../../../types';
import { BacnetIpConnectionFields } from './BacnetIpConnectionFields';
import { BeckhoffAdsConnectionFields } from './BeckhoffAdsConnectionFields';
import { EthernetIpConnectionFields } from './EthernetIpConnectionFields';
import { MitsubishiMcConnectionFields } from './MitsubishiMcConnectionFields';
import { OmronFinsConnectionFields } from './OmronFinsConnectionFields';
import { SiemensS7ConnectionFields } from './SiemensS7ConnectionFields';
import { SqlDatabaseConnectionFields } from './SqlDatabaseConnectionFields';
import type { ProtocolFieldsProps } from './ProtocolFieldsUi';

export const NewProtocolFields: React.FC<ProtocolFieldsProps & { protocol: StructuredProtocol }> = ({ protocol, ...props }) => {
  switch (protocol) {
    case 'siemens_s7':
      return <SiemensS7ConnectionFields {...props} />;
    case 'mitsubishi_mc':
      return <MitsubishiMcConnectionFields {...props} />;
    case 'ethernet_ip':
      return <EthernetIpConnectionFields {...props} />;
    case 'omron_fins':
      return <OmronFinsConnectionFields {...props} />;
    case 'beckhoff_ads':
      return <BeckhoffAdsConnectionFields {...props} />;
    case 'bacnet_ip':
      return <BacnetIpConnectionFields {...props} />;
    case 'sql_database':
      return <SqlDatabaseConnectionFields {...props} />;
  }
};
